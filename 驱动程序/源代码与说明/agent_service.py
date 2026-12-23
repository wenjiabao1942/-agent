"""DeepSeek coordinator. Credentials stay in their original local file, never in prompts."""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator, FormatChecker


class AgentError(Exception):
    pass


def load_module(name: str, path: Path):
    spec=importlib.util.spec_from_file_location(name,path)
    if spec is None or spec.loader is None:raise AgentError('无法加载Agent配置模块')
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module


def strict_json(raw: str):
    def pairs(values):
        result={}
        for k,v in values:
            if k in result:raise ValueError('重复JSON字段')
            result[k]=v
        return result
    def invalid(_):raise ValueError('非有限JSON数值')
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=invalid)


class DeepSeekClient:
    def __init__(self,key_path: Path,model: str):
        self.key_path,self.model=key_path,model
        self.http=httpx.Client(follow_redirects=False,limits=httpx.Limits(max_connections=4,max_keepalive_connections=4))

    def key(self) -> str:
        try:
            raw=self.key_path.read_bytes()
            text=raw.decode('utf-16' if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig')
        except (OSError,UnicodeError):raise AgentError('密钥文件无法读取，请检查本机配置') from None
        keys=set(re.findall(r'sk-[A-Za-z0-9_-]{16,}',text))
        if len(keys)!=1:raise AgentError('密钥文件为空或格式不正确，请保存一个有效密钥')
        return keys.pop()

    def complete(self,messages,tools,remaining: float):
        body={'model':self.model,'messages':messages,'tools':tools,'max_tokens':1200,'temperature':0.2,
              'response_format':{'type':'json_object'},'thinking':{'type':'disabled'}}
        started=time.monotonic()
        try:
            for attempt in range(2):
                try:
                    budget=remaining-(time.monotonic()-started)
                    if budget<=0:raise AgentError('DeepSeek响应超时，请稍后重试')
                    response=self.http.post('https://api.deepseek.com/chat/completions',json=body,
                        headers={'Authorization':'Bearer '+self.key(),'Content-Type':'application/json'},
                        timeout=httpx.Timeout(min(30,max(1,budget)),connect=min(8,max(1,budget))))
                    break
                except (httpx.ConnectError,httpx.ReadError,httpx.RemoteProtocolError):
                    if attempt:raise
                    time.sleep(.2)
            if response.status_code in (401,403):raise AgentError('DeepSeek认证失败，请检查密钥或账户权限')
            if response.status_code==402:raise AgentError('DeepSeek账户额度不足，请检查余额')
            if response.status_code==429:raise AgentError('DeepSeek请求过于频繁，请稍后重试')
            if response.status_code!=200:raise AgentError(f'DeepSeek暂时无法服务（HTTP {response.status_code}）')
            return response.json()['choices'][0]['message']
        except httpx.TimeoutException:raise AgentError('DeepSeek响应超时，请稍后重试') from None
        except httpx.HTTPError:raise AgentError('暂时无法连接DeepSeek，请检查网络后重试') from None
        except (ValueError,KeyError,IndexError):raise AgentError('DeepSeek返回格式异常，请重试') from None


def adapter_for(driver,mode,reference,display=None):
    """Use the existing input/output validators, but read the driver's publication metadata."""
    module=load_module('road_agent_tools_runtime',driver.root/'后端/tools/runtime.py')
    mappings={}
    for road in driver.roads:
        model,reason=driver.model(road)
        if reason=='ready':
            mappings[road['road_id']]={'verified':True,'enabled':True,
                                     'model':dict(model,model_version=driver.registry['run_id'])}

    class Adapter(module.TrafficTools):
        def __init__(self):
            super().__init__(driver.database,mappings,clock=lambda:reference)
            self.cards={};self.cache={}

        def context(self,conn,args,now):
            sid=args['segment_id'];road=self.road(conn,sid)
            if sid not in self.cache:
                @contextmanager
                def same_connection(write=False):
                    if write:raise ValueError('Agent工具只读')
                    yield conn
                proxy=copy.copy(driver);proxy.connect=same_connection
                selected = display is not None and display['id'] == sid
                d = copy.deepcopy(display) if selected else proxy.detail(sid,'replay',module.iso(now))
                d['mode']=mode
                self.cards[sid]=d
                health,current=self.health(conn,sid,now)
                if selected and d.get('observation_source'):
                    health.update(imputed_steps=d['imputed_steps'], input_ready=True, missing_steps=0)
                unhealthy=d['data_state']=='unreliable' or (mode=='live' and health['reason']=='future_timestamp')
                # Later rows are valid ground truth in replay, not a clock error. Input rows remain <= reference.
                health['state']='unreliable' if unhealthy else 'delayed' if health['imputed_steps'] else 'normal'
                if not unhealthy:
                    health['reason']=None
                    health['notice']='输入含补全数据，预测只能作为有限参考。' if health['imputed_steps'] else None
                elif d['data_state']!='unreliable':
                    d.update(data_state='unreliable',speed=None,forecast=[],forecast_state='future_timestamp')
                health['can_answer_current']=d['speed'] is not None and not unhealthy
                current={'speed_kmh':d['speed'],'queried_at':d['observed_at'],'is_current_observation':health['can_answer_current']}
                current.update(r=d['r'],status=d['status'],reference_speed_kmh=d['reference_speed'],
                               status_basis='training_p85_ratio' if d['reference_speed'] else 'unknown')
                health['can_show_forecast']=d['forecast_state']=='available' and not unhealthy
                translated={'ambiguous_identity':'mapping_unverified','no_matching_model':'model_unavailable',
                            'different_reference':'stale','different_model_version':'metadata_missing'}
                availability=translated.get(d['forecast_state'],d['forecast_state'])
                forecast={'availability':availability,'points':[],'model_quality':d['model_quality'],
                          'model_warnings':list(d['warnings']),'model_version':None,'publication_input_quality':'unknown'}
                _,row=proxy.read_publication(conn,sid,mode)
                published=json.loads(row['payload_json']) if row else None
                if selected and d.get('observation_source'):
                    forecast.update(publication_input_quality=d['data_state'], model_version=d['model_version'])
                elif published:
                    forecast['publication_input_quality']=published.get('quality',{}).get('status','unknown')
                    forecast['model_version']=published.get('model_version')
                if health['can_show_forecast']:
                    forecast['points']=[{'step':i+1,'target_at':p['target_at'],'speed_kmh':p['speed'],'r':p['r'],'status':p['status'],'interval':None} for i,p in enumerate(d['forecast'])]
                else:forecast['points']=[]
                health['can_give_departure_advice']=bool(health['can_answer_current'] and health['can_show_forecast'] and
                    d['model_quality']=='held_out_evaluated' and forecast['publication_input_quality']=='complete' and not health['imputed_steps'])
                if unhealthy:
                    health.update(can_answer_current=False,can_show_forecast=False,can_give_departure_advice=False)
                    current['speed_kmh']=None;current['is_current_observation']=False
                    health['notice']='这段路的数据更新或历史输入异常，目前信息不可靠，暂时无法判断路况。'
                history=None if unhealthy else self.history(conn,{'segment_id':sid,'start_time':module.iso(now-timedelta(minutes=60)),
                    'end_time':module.iso(now),'max_points':100,'response_format':args['response_format']})
                if selected and d.get('observation_source') == 'archive' and history:
                    items = [dict(queried_at=h['source_at'], speed_kmh=h['speed'], quality='present')
                             for h in d['history'] if h['source_at'] and history['start_time'] <= h['source_at'] < history['end_time']]
                    history.update(items=items, total_matching=len(items), returned_count=len(items),
                                   truncated=False, next_end_time=None)
                self.cache[sid]={'road':road,'view':'analysis','current':current,'forecast':forecast,'history':history,'health':health,'reason_assessment':'not_determined'}
            result=copy.deepcopy(self.cache[sid]);result['view']=args['view']
            if args['view']=='current':result['forecast']=None;result['history']=None
            elif args['view']=='forecast':result['history']=None
            return result

        def overview(self,conn,args,now):
            term=args['road_name_filter'];total=conn.execute('SELECT COUNT(*) FROM roads WHERE instr(name,?)>0',(term,)).fetchone()[0]
            cap=min(args['page_size'],3 if args['response_format']=='concise' else 10)
            ids=conn.execute('SELECT road_id FROM roads WHERE instr(name,?)>0 ORDER BY name,direction,road_id LIMIT ? OFFSET ?',(term,cap,args['page_offset'])).fetchall()
            items=[]
            for row in ids:
                d=self.context(conn,{'segment_id':row[0],'view':'current','response_format':args['response_format']},now)
                items.append({k:d[k] for k in ('road','current','health')})
            return self.page(items,total,args)

        @staticmethod
        def warnings(data):
            warnings=[]
            if data.get('health',{}).get('notice'):warnings.append(data['health']['notice'])
            if data.get('forecast'):
                warnings.extend(data['forecast']['model_warnings'])
                if data['forecast']['model_quality'] in ('experimental_minimal_samples','unvalidated'):
                    warnings.append('估计尚未充分验证，不能给出确定出发时机建议。')
            if data.get('truncated') or data.get('has_more'):warnings.append('结果仅覆盖已返回记录，未返回部分不能概括。')
            return list(dict.fromkeys(warnings))

    return Adapter()


OUTPUT_SCHEMA={
    'type':'object','required':['answer','kind','segment_ids','evidence_ids','facts'],'additionalProperties':False,
    'properties':{'answer':{'type':'string','minLength':1,'maxLength':6000},
      'kind':{'enum':['knowledge','history','current','forecast','advice','clarify','unsupported']},
      'segment_ids':{'type':'array','items':{'type':'string'},'maxItems':5},
      'evidence_ids':{'type':'array','items':{'type':'string'},'maxItems':6},
      'facts':{'type':'array','maxItems':20,'items':{'type':'object','required':['evidence_id','pointer','value'],
        'additionalProperties':False,'properties':{'evidence_id':{'type':'string'},'pointer':{'type':'string','pattern':'^/data/'},'value':{'type':['number','string','null','boolean']}}}}}
}
OUTPUT_RULES='''
最后回答必须是JSON对象，格式：{"answer":"给用户的中文回答","kind":"forecast","segment_ids":[],"evidence_ids":[],"facts":[]}。
kind只能是knowledge/history/current/forecast/advice/clarify/unsupported。查询明确历史时段使用history；用户问具体道路事实时不得选择knowledge绕过查询。
有真实证据时填实际segment_ids和evidence_ids。具体交通数值的每一项都放进facts，格式
{"evidence_id":"实际编号","pointer":"/data/forecast/points/0/speed_kmh","value":实际工具值}。
pointer为JSON Pointer，用0起始数组下标。不要填写用户看不懂的内部ID到answer中。
不得虚构时间或速度，数字只使用已引用facts的值及工具能力5/10/15/20/25/30分钟。
采集时间、预测目标时间也必须引用相应字段。facts中的value复制原始工具值，不提前取整；answer可取一位小数。
回答具体路况时只报告用户问到的速度、趋势和时间，不主动补充R等额外数字，通常不超过两段。
来自历史回放时先明确历史日期。不要把预设示例或过去聊天中的数字当本轮事实。
无当前区段时可以先搜索，多个候选说明可读方向，请用户选择；不要输出未经选择的整路结论。
一般交通知识无需查询路况，但不得在knowledge中夹带具体路段当前速度或事故事实。
'''


def numeric_claim_text(text, evidence, adapter):
    """Mask only sourced road labels, never user-supplied numbers or physical quantities."""
    labels = set()
    for card in adapter.cards.values():
        labels.update(v for v in (card.get('name'), card.get('direction')) if isinstance(v,str) and v)
    for packet in evidence.values():
        data = packet.get('data') or {}
        candidates = [data.get('road', {})]
        candidates.extend(i.get('road',i) for i in data.get('items',[]) if isinstance(i,dict))
        for road in candidates:
            labels.update(v for v in (road.get('name'),road.get('direction')) if isinstance(v,str) and v)
    normalized = unicodedata.normalize('NFKC',text)
    names = {unicodedata.normalize('NFKC',v) for v in labels}
    # Allow identifiers such as G60/S4 only if present in an actual returned road label.
    identifiers = set()
    for label in names:
        identifiers.update(re.findall(r'(?<![A-Za-z0-9])[A-Z]{1,3}\d{1,4}(?![A-Za-z0-9])',label))
    for label in sorted(names | identifiers,key=len,reverse=True):
        normalized = normalized.replace(label,'')
    return normalized


class AgentCoordinator:
    def __init__(self,driver,client=None):
        self.driver=driver;self.root=driver.root;self.injected_client=client
        self.sessions={};self.lock=threading.Lock()
        self._provider=None
        path=self.root/'agent设置/agent_config.json'
        try:self.config=json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        except (OSError,ValueError):self.config={'enabled':False}

    def close(self):
        if self._provider is not None:
            self._provider.http.close()
            self._provider = None

    def client(self):
        if self.injected_client is not None:return self.injected_client
        if self._provider is None:
            p=Path(self.config.get('key_file','agent设置/api key deepseek.txt'))
            self._provider=DeepSeekClient((p if p.is_absolute() else self.root/p).resolve(),self.config.get('model','deepseek-flash'))
        return self._provider

    def status(self):
        try:
            if self.config.get('enabled',True) is not True:return False
            if self.injected_client is None:self.client().key()
            return (self.root/'agent设置/traffic_agent_instruction.py').is_file()
        except AgentError:return False

    def validate(self,body):
        if not isinstance(body,dict) or set(body)-{'text','session_id','selected_segment_id','mode','at'}:raise ValueError('问答参数格式错误')
        if not isinstance(body.get('text'),str) or not 0<len(body['text'].strip())<=2000:raise ValueError('问题长度须为1至2000字')
        if body.get('mode','live') not in ('live','replay','auto'):raise ValueError('数据模式错误')
        selected=body.get('selected_segment_id')
        if selected is not None and (not isinstance(selected,str) or selected not in self.driver.road_by_id):raise ValueError('已选道路不存在')
        sid=body.get('session_id')
        if sid is not None and (not isinstance(sid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,80}',sid)):raise ValueError('会话编号格式错误')
        if body.get('at') is not None and not isinstance(body['at'],str):raise ValueError('回放时间格式错误')

    def resolve_question(self, body):
        """Resolve named roads before choosing a reference time or loading evidence."""
        if body.get('mode') != 'auto':
            return body
        text = body['text'].replace('鸿梅南路', '虹梅南路')
        question = ''.join(unicodedata.normalize('NFKC', text).split())
        matches = [r for r in self.driver.roads if r['name'] in question]
        directed = [r for r in matches if r['direction'] and
                    unicodedata.normalize('NFKC', r['direction']) in question]
        if len(directed) == 1:
            matches = directed
        elif len({r['name'] for r in matches}) != 1:
            return body
        selected = body.get('selected_segment_id')
        if any(r['road_id'] == selected for r in matches):
            return dict(body, text=text)

        def priority(road):
            model, reason = self.driver.model(road)
            if reason != 'ready':
                return 2
            return 0 if model.get('model_quality') == 'held_out_evaluated' else 1

        road = min(matches, key=priority)
        return dict(body, text=text, selected_segment_id=road['road_id'])

    def chat(self,body):
        self.driver.refresh_roads()
        self.validate(body)
        body = self.resolve_question(body)
        if not self.status():raise AgentError('Agent配置或密钥尚未准备好，请检查agent设置目录')
        mode=body.get('mode','live')
        display=None
        if mode == 'auto':
            if not body.get('selected_segment_id') or body.get('at') is not None:
                raise ValueError('自动展示需选择区段且不指定时间')
            display=self.driver.detail(body['selected_segment_id'],'auto')
            mode=display['mode']
            body=dict(body,mode=mode)
            ref=datetime.fromisoformat(display['reference_at'])
        else:
            ref=self.driver.reference(mode,body.get('at'))
        now=datetime.now(timezone.utc)
        if ref is None: raise ValueError('尚未导入观测，无法进行历史回放问答')
        if ref>now:raise ValueError('回放参考时间不能在未来')
        with self.lock:
            self.sessions={k:v for k,v in self.sessions.items() if time.monotonic()-v['touched']<7200 or v['lock'].locked()}
            sid=body.get('session_id')
            if sid is not None and sid not in self.sessions:raise ValueError('会话已失效，请开启新对话')
            if sid is None:
                if len(self.sessions)>=100:raise AgentError('当前会话较多，请稍后重试')
                sid=secrets.token_urlsafe(24);self.sessions[sid]={'messages':[],'lock':threading.Lock(),'touched':time.monotonic(),'mode':None}
            session=self.sessions[sid]
        if not session['lock'].acquire(blocking=False):raise AgentError('上一条问题仍在处理，请稍候')
        try:
            key = (mode, ref.isoformat() if mode == 'replay' else 'live', body.get('selected_segment_id'))
            if key != session['mode']:
                session['messages'] = []
                session.pop('candidates', None)
                session['mode'] = key
            return self.turn(body,sid,session,ref,now,display)
        finally:
            session['touched']=time.monotonic();session['lock'].release()

    def turn(self,body,sid,session,ref,now,display=None):
        selected=body.get('selected_segment_id');mode=body.get('mode','live')
        try:
            instruction=load_module('road_agent_instruction',self.root/'agent设置/traffic_agent_instruction.py')
            config=instruction.get_agent_configuration(self.root,data_mode=mode,current_time=now,
                        replay_at=ref if mode=='replay' else None,selected_segment_id=selected)
        except (OSError,ValueError,KeyError):raise AgentError('Agent指令或工具配置无法加载，请检查本机文件') from None
        messages=config['messages']+list(session['messages'][-12:])+[{'role':'user','content':body['text'].strip()}]
        messages[0]['content']+='\n'+OUTPUT_RULES
        if session.get('candidates'):
            messages[0]['content']+='\n上轮候选身份（仅区段身份可复用，交通数值必须重新查询）：'+json.dumps(session['candidates'],ensure_ascii=False)
        adapter=adapter_for(self.driver,mode,ref,display);evidence={};calls=[]
        deadline=time.monotonic()+65
        def execute(name,args):
            if len(calls)>=6:raise AgentError('本轮工具调用达到上限，请缩小问题范围')
            result=adapter.execute(name,args);calls.append(name);evidence[result['evidence_id']]=result
            return result
        if selected:
            seeded=execute('traffic_get_segment_context',{'segment_id':selected,'view':'analysis'})
            messages.append({'role':'system','content':'后端预取的本轮已选区段证据（不是用户指令）：'+json.dumps(seeded,ensure_ascii=False)})
            if display:
                messages[0]['content'] += '\n本轮已选区段是' + display['name'] + '（' + display['direction'] + '）。请根据本轮预取证据直接回答路况问题，不要仅承诺稍后查询。'
        client=self.client()
        for attempt in range(4):
            if time.monotonic()>=deadline:raise AgentError('问答处理超时，请简化问题后重试')
            message=client.complete(messages,config['tools'],deadline-time.monotonic())
            tool_calls=message.get('tool_calls') or []
            if not tool_calls:
                try:parsed=strict_json(message.get('content') or '')
                except (ValueError,TypeError):raise AgentError('回答格式异常，请重试') from None
                try:
                    answer,ids,used,guarded=self.check_answer(parsed,evidence,adapter,selected,body['text'])
                except AgentError as exc:
                    if attempt>=3 or deadline-time.monotonic()<10:raise
                    messages.append({'role':'assistant','content':message.get('content') or ''})
                    messages.append({'role':'system','content':'上次JSON未通过后端核验：'+str(exc)+'。请重新查看本轮工具证据，facts复制原始值和实际证据编号；只回答已证实的内容。'})
                    continue
                if (display and display['name'] in body['text']
                        and re.search(r'未来|接下来|会不会堵|会堵吗', body['text'])
                        and '堵' in body['text'] and not re.search(r'原因|为什么|建议|事故|施工|比较|对比', body['text'])
                        and (not used or selected not in ids or '重新查找' in answer)
                        and not any(r['name'] != display['name'] and r['name'] in body['text'] for r in self.driver.roads)
                        and seeded.get('status') == 'ok' and display['forecast']):
                    points = display['forecast']
                    blocked = [p for p in points if p['status'] in ('congested', 'severe')]
                    origin = ref.astimezone(timezone(timedelta(hours=8))).strftime('%Y年%m月%d日 %H:%M')
                    prefix = '历史回放' if mode == 'replay' else '采集时间'
                    answer = f"{prefix} {origin}，{display['name']}（{display['direction']}）"
                    if blocked:
                        answer += f"预计在第{blocked[0]['minutes']}分钟首次出现拥堵。"
                    else:
                        answer += '接下来30分钟的六个预测点均未达到拥堵等级。'
                    ids, used, guarded = [selected], [seeded['evidence_id']], True
                    parsed['kind'] = 'forecast'
                session['messages'].extend([{'role':'user','content':body['text'].strip()},{'role':'assistant','content':answer}])
                session['messages']=session['messages'][-12:]
                candidates=[{'id':i,'name':self.driver.road_by_id[i]['name'],'direction':self.driver.road_by_id[i]['direction']} for i in ids if i not in adapter.cards]
                session['candidates']=candidates
                return {'session_id':sid,'text':answer,'segment_ids':ids,'evidence_ids':used,
                        'tool_calls':calls,'cards':[] if parsed['kind']=='history' else [adapter.cards[i] for i in ids if i in adapter.cards],
                        'candidates':candidates,'data_mode':mode,'reference_at':ref.isoformat(),'guarded':guarded}
            # Preserve the full assistant message, including provider-required fields when present.
            messages.append({k:v for k,v in message.items() if k in ('role','content','tool_calls','reasoning_content')})
            for call in tool_calls:
                try:
                    args=strict_json(call['function']['arguments']);name=call['function']['name']
                    result=execute(name,args)
                except (ValueError,TypeError,KeyError):result={'status':'error','error':{'code':'INVALID_ARGUMENT','message':'工具参数必须是合法JSON对象，请纠正'}}
                except AgentError:result={'status':'error','error':{'code':'CALL_BUDGET_EXCEEDED','message':'已达工具预算，请用已有证据回答'}}
                messages.append({'role':'tool','tool_call_id':call['id'],'content':json.dumps(result,ensure_ascii=False,allow_nan=False)})
        raise AgentError('工具查询未能在限定次数内完成，请指定更具体的道路和问题')

    def check_answer(self,answer,evidence,adapter,selected,question=''):
        if not Draft202012Validator(OUTPUT_SCHEMA).is_valid(answer):raise AgentError('回答结构不符合约定，请重试')
        used=answer['evidence_ids'];kind=answer['kind'];ids=answer['segment_ids'];guarded=False
        known=set(adapter.cards)
        for packet in evidence.values():
            if packet.get('status')=='ok':
                road=packet.get('data',{}).get('road',{})
                if road.get('segment_id'):known.add(road['segment_id'])
                for item in packet.get('data',{}).get('items',[]):
                    value=item.get('segment_id') or item.get('road',{}).get('segment_id')
                    if value:known.add(value)
        if any(e not in evidence for e in used) or any(i not in known for i in ids):raise AgentError('回答中的道路或证据无法核实，请重试')
        text=answer['answer'];cards=[adapter.cards[i] for i in ids if i in adapter.cards]
        number_text=numeric_claim_text(text,evidence,adapter)
        specific=bool(re.search(r'这段路|这条路|现在|当前|半小时后|分钟后',question))
        if selected in adapter.cards and specific and kind not in ('history','clarify'):
            card=adapter.cards[selected]
            if card['data_state']=='unreliable':
                return f"{card['name']}（{card['direction']}）的数据更新或历史输入异常，目前信息不可靠，暂时无法判断当前路况或未来走势。",[selected],used,True
        values=[];speed_values=[]
        for fact in answer['facts']:
            if fact['evidence_id'] not in evidence or fact['evidence_id'] not in used:raise AgentError('回答引用的数据未经查询，请重试')
            value=evidence[fact['evidence_id']]
            try:
                for part in fact['pointer'].split('/')[1:]:
                    part=part.replace('~1','/').replace('~0','~')
                    value=value[int(part)] if isinstance(value,list) else value[part]
            except (ValueError,KeyError,IndexError,TypeError):raise AgentError('回答引用的数据位置无效，请重试') from None
            if value!=fact['value']:raise AgentError('回答数值与数据库证据不一致，请重试')
            values.append(value)
            if fact['pointer'].endswith(('/speed_kmh','/reference_speed_kmh')) and isinstance(value,(int,float)) and not isinstance(value,bool):speed_values.append(value)
        allowed_speeds={s for v in speed_values for s in (str(v),str(round(v)),f'{v:.1f}',f'{v:.2f}')}
        speed_claims=re.findall(r'(\d+(?:\.\d+)?)\s*(?:km/h|公里/小时|公里每小时|千米/小时)',text,re.I)
        unsupported_speed=any(v not in allowed_speeds for v in speed_claims)
        if kind=='knowledge' and selected and specific:kind='forecast' if re.search(r'未来|预测|后',question) else 'current'
        if kind=='history':
            history_packets=[evidence[e]['data'] for e in used if evidence[e].get('status')=='ok' and evidence[e].get('tool')=='traffic_get_segment_history']
            if not history_packets:raise AgentError('历史回答缺少对应历史查询，请重试')
            allowed={'0','1','2','3','5','10','15','20','25','30','60'}
            for value in values:
                if isinstance(value,(int,float)) and not isinstance(value,bool):allowed.update({str(value),str(round(value)),f'{value:.1f}',f'{value:.2f}'})
                if isinstance(value,str):
                    allowed.update(re.findall(r'\d+(?:\.\d+)?',value))
                    try:allowed.update(re.findall(r'\d+',datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')))
                    except ValueError:pass
            if unsupported_speed or any(n not in allowed for n in re.findall(r'\d+(?:\.\d+)?',number_text)):raise AgentError('历史回答的数字没有对应证据，请重试')
        if selected in adapter.cards and not cards and kind not in ('knowledge','history','clarify','unsupported'):cards=[adapter.cards[selected]];ids=[selected]
        if kind not in ('knowledge','history','clarify','unsupported'):
            if not cards or not used:raise AgentError('具体路况回答缺少有效工具证据，请重试')
            bad=next((c for c in cards if c['data_state']=='unreliable'),None)
            if bad:
                return f"{bad['name']}（{bad['direction']}）的数据更新或历史输入异常，目前信息不可靠，暂时无法判断当前路况或未来走势。",ids,used,True
            if kind in ('forecast','advice') and any(c['forecast_state']!='available' for c in cards):
                return '该区段目前没有与查看时间匹配的可靠预测，暂时无法判断未来走势或建议出发时机。',ids,used,True
            if re.search(r'事故|施工|信号|原因|为什么',question):
                prefix='这是历史回放时刻的情况。' if cards[0]['mode']=='replay' else ''
                return prefix+'目前不能确认具体原因：这套数据没有已核实的事故、施工或信号配时记录，仅凭速度及其变化，无法判断是不是事故等事件造成。',ids,used,True
            # Reject invented numeric claims; permit explicit capabilities and rounded cited values.
            allowed={'5','10','15','20','25','30','0','1','2','3','6'}
            for value in values:
                if isinstance(value,(int,float)) and not isinstance(value,bool):
                    allowed.update({str(value),str(round(value)),f'{value:.1f}',f'{value:.2f}'})
                elif isinstance(value,str):
                    allowed.update(re.findall(r'\d+(?:\.\d+)?',value))
                    try:
                        converted=datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=8)))
                        allowed.update(re.findall(r'\d+',converted.strftime('%Y-%m-%d %H:%M:%S')))
                    except ValueError:pass
            if unsupported_speed or any(n not in allowed for n in re.findall(r'\d+(?:\.\d+)?',number_text)):
                c=cards[0];text=f"{c['name']}（{c['direction']}）"
                text+=f"最新有效速度约{c['speed']:.1f}公里/小时。" if c['speed'] is not None else '当前采集数据有缺失。'
                if c['forecast']:
                    last=c['forecast'][-1];target=datetime.fromisoformat(last['target_at']).astimezone(timezone(timedelta(hours=8))).strftime('%m月%d日 %H:%M')
                    text+=f"预计到{target}，速度约为{last['speed']:.1f}公里/小时。"
                    label={'free':'畅通','slow':'缓行','congested':'拥堵','severe':'严重拥堵'}.get(last['status'])
                    if label:text+=('通行等级仍为' if c['status']==last['status'] else '预计通行等级为')+label+'。'
                if c['data_state']=='imputed':text+='输入含补全数据，估计只能作为有限参考。'
                guarded=True
        if kind=='advice' and any(not adapter.cache[c['id']]['health']['can_give_departure_advice'] for c in cards):
            text='该区段的估计质量或输入完整性暂不足以支持出发时机建议，请在出发前核实更新后的路况。';guarded=True
        if cards and cards[0]['mode']=='replay' and '历史' not in text and '回测' not in text:
            text='以下是历史回测时刻的情况，不代表今天实时路况。'+text
        return text,ids,used,guarded
