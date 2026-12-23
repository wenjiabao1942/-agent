"""Offline coordinator checks against the delivered database, read-only; no paid calls."""
import io
import json
import sys
import unittest
from datetime import datetime,timezone
from pathlib import Path

_home=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(_home/"源代码与说明" if (_home/"源代码与说明").is_dir() else _home))
from driver import Driver,App
from agent_service import AgentCoordinator,AgentError,adapter_for


class ReplyClient:
    def __init__(self,change=None):self.change=change;self.calls=0
    def complete(self,messages,tools,remaining):
        self.calls+=1
        seed=next((m['content'] for m in messages if m['role']=='system' and m['content'].startswith('后端预取')),None)
        if seed:
            p=json.loads(seed.split('：',1)[1]);d=p['data'];eid=p['evidence_id'];sid=d['road']['segment_id']
            obj={'answer':'该区段数据不可靠，暂时无法判断。','kind':'current','segment_ids':[sid],'evidence_ids':[eid],'facts':[]}
            if d['health']['can_answer_current']:
                v=d['current']['speed_kmh'];obj.update(answer=f'参考时刻速度约{v}公里/小时。',facts=[{'evidence_id':eid,'pointer':'/data/current/speed_kmh','value':v}])
        else:
            obj={'answer':'R是速度与本系统参考速度的比值。','kind':'knowledge','segment_ids':[],'evidence_ids':[],'facts':[]}
        if self.change:self.change(obj)
        return {'role':'assistant','content':json.dumps(obj,ensure_ascii=False)}


class AgentChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(__file__).resolve().parents[2]
        if not (cls.root/'agent设置/traffic_agent_instruction.py').is_file():raise unittest.SkipTest('需要本项目的instruction配置')
        cls.d=Driver(cls.root);cls.ref=cls.d.reference('replay')
        cls.sid=next((r['id'] for r in cls.d.listing()['items'] if r['model_state']=='ready' and cls.d.detail(r['id'],'replay',cls.ref.isoformat())['forecast_state']=='available'),None)
        if not cls.sid:raise unittest.SkipTest('需要已发布的真实历史回放预测')

    def setUp(self):
        self.client=ReplyClient();self.agent=AgentCoordinator(self.d,self.client)
        self.body={'text':'这段路当时速度怎样？','mode':'replay','selected_segment_id':self.sid}

    def test_named_road_overrides_selected_road_endpoint(self):
        previous = next(r for r in self.d.roads if r['name'] == '虹梅南路' and r['direction'] == '从东川路到银都路')
        first = self.agent.chat(dict(self.body, mode='auto', selected_segment_id=previous['road_id']))
        def incomplete(answer):
            answer.update(kind='clarify', answer='我先重新查找区段。', segment_ids=[], evidence_ids=[], facts=[])
        self.agent.injected_client = ReplyClient(incomplete)
        result = self.agent.chat(dict(self.body, text='东川路的未来拥堵吗', mode='auto',
                                      selected_segment_id=previous['road_id'], session_id=first['session_id']))
        self.assertEqual(result['cards'][0]['name'], '东川路')
        self.assertEqual(len(result['cards'][0]['forecast']), 6)
        self.assertTrue(result['evidence_ids'])
        self.assertNotIn('重新查找', result['text'])

    def test_known_publication_metadata_and_cards(self):
        a=adapter_for(self.d,'replay',self.ref)
        r=a.execute('traffic_get_segment_context',{'segment_id':self.sid,'view':'forecast'})
        self.assertEqual(r['data']['forecast']['availability'],'available')
        self.assertIn(r['data']['forecast']['publication_input_quality'],('complete','imputed'))
        self.assertEqual(r['data']['forecast']['points'][5]['speed_kmh'],a.cards[self.sid]['forecast'][5]['speed'])

    def test_replay_does_not_read_later_ground_truth(self):
        a=adapter_for(self.d,'replay',self.ref);r=a.execute('traffic_get_segment_context',{'segment_id':self.sid})
        self.assertNotEqual(r['data']['health']['reason'],'future_timestamp')
        for point in r['data']['history']['items']:self.assertLess(datetime.fromisoformat(point['queried_at']),self.ref)

    def test_live_data_failure_blocks_answer(self):
        r=self.agent.chat(dict(self.body,mode='live',text='这段路现在速度是多少？'))
        self.assertTrue(r['guarded']);self.assertIn('不可靠',r['text']);self.assertIsNone(r['cards'][0]['speed'])

    def test_session_followup_and_context(self):
        a=self.agent.chat(self.body);b=self.agent.chat(dict(self.body,text='那刚才呢？',session_id=a['session_id']))
        self.assertEqual(a['session_id'],b['session_id']);self.assertEqual(b['segment_ids'],[self.sid])

    def test_unknown_session_rejected(self):
        with self.assertRaises(ValueError):self.agent.chat(dict(self.body,session_id='A'*24))

    def test_invented_fact_rejected(self):
        self.agent.injected_client=ReplyClient(lambda o:o['facts'][0].update(value=999))
        with self.assertRaises(AgentError):self.agent.chat(self.body)

    def test_invented_number_in_prose_is_guarded(self):
        self.agent.injected_client=ReplyClient(lambda o:o.update(answer='当前速度999公里/小时。'))
        r=self.agent.chat(self.body);self.assertTrue(r['guarded']);self.assertNotIn('999',r['text'])

    def test_step_number_cannot_be_used_as_fake_speed(self):
        self.agent.injected_client=ReplyClient(lambda o:o.update(answer='当前速度约6公里/小时。'))
        r=self.agent.chat(self.body);self.assertTrue(r['guarded']);self.assertNotRegex(r['text'],r'(?<![\d.])6公里/小时')

    def test_unknown_evidence_rejected(self):
        self.agent.injected_client=ReplyClient(lambda o:o.update(evidence_ids=['invented']))
        with self.assertRaises(AgentError):self.agent.chat(self.body)

    def test_cause_question_not_replaced_by_speed_summary(self):
        r=self.agent.chat(dict(self.body,text='那可以确认是事故导致的吗？'))
        self.assertIn('不能确认',r['text']);self.assertIn('事故',r['text'])

    def test_general_knowledge_without_traffic_query(self):
        r=self.agent.chat({'text':'R是什么意思？','mode':'live'})
        self.assertEqual(r['tool_calls'],[]);self.assertIn('参考速度',r['text'])

    def test_historical_query_allowed_when_live_data_is_stale(self):
        outer=self
        class HistoryClient:
            calls=0
            def complete(client,messages,tools,remaining):
                client.calls+=1
                if client.calls==1:
                    from datetime import timedelta
                    args={'segment_id':outer.sid,'start_time':(outer.ref-timedelta(hours=1)).isoformat(),'end_time':outer.ref.isoformat()}
                    return {'role':'assistant','content':None,'tool_calls':[{'id':'history_call','type':'function','function':{'name':'traffic_get_segment_history','arguments':json.dumps(args)}}]}
                packet=json.loads(messages[-1]['content']);items=packet['data']['items'];index=next(i for i in reversed(range(len(items))) if items[i]['speed_kmh'] is not None)
                v=items[index]['speed_kmh'];eid=packet['evidence_id']
                return {'role':'assistant','content':json.dumps({'answer':f'该历史时段末的有效速度约{v}公里/小时。','kind':'history','segment_ids':[outer.sid],'evidence_ids':[eid],
                   'facts':[{'evidence_id':eid,'pointer':f'/data/items/{index}/speed_kmh','value':v}]})}
        self.agent.injected_client=HistoryClient()
        r=self.agent.chat(dict(self.body,mode='live',text='查这段路在12月3日的历史速度。'))
        self.assertIn('历史时段',r['text']);self.assertIn('traffic_get_segment_history',r['tool_calls'])

    def test_http_origin_and_json_constraints(self):
        previous=self.d.agent;self.d.agent=self.agent
        try:
            app=App(self.d);raw=json.dumps(self.body).encode()
            for origin,ctype in [('https://untrusted.invalid','application/json'),('http://127.0.0.1:8780','text/plain')]:
                statuses=[];b=b''.join(app({'REQUEST_METHOD':'POST','PATH_INFO':'/api/agent/chat','HTTP_ORIGIN':origin,'SERVER_PORT':'8780',
                  'CONTENT_TYPE':ctype,'CONTENT_LENGTH':str(len(raw)),'wsgi.input':io.BytesIO(raw)},lambda s,h:statuses.append(s)))
                self.assertTrue(statuses[0].startswith('400'));self.assertIn('error',json.loads(b))
        finally:self.d.agent=previous

    def test_client_cannot_supply_tool_results_or_key(self):
        with self.assertRaises(ValueError):self.agent.chat(dict(self.body,tools=[{}]))
        with self.assertRaises(ValueError):self.agent.chat(dict(self.body,api_key='never-accepted'))

    def test_full_tool_call_loop_without_paid_api(self):
        class LoopClient:
            calls=0
            def complete(client,messages,tools,remaining):
                client.calls+=1
                if client.calls==1:
                    return {'role':'assistant','content':None,'tool_calls':[{'id':'test_call','type':'function','function':{'name':'traffic_search_road_segments','arguments':'{"road_name":"东川路","page_size":2}'}}]}
                packet=json.loads(messages[-1]['content'])
                return {'role':'assistant','content':json.dumps({'answer':'有多个区段，请选择具体方向。','kind':'clarify','segment_ids':[p['segment_id'] for p in packet['data']['items']],
                    'evidence_ids':[packet['evidence_id']],'facts':[]})}
        self.agent.injected_client=LoopClient();r=self.agent.chat({'text':'东川路怎样？','mode':'replay'})
        self.assertEqual(r['tool_calls'],['traffic_search_road_segments']);self.assertEqual(len(r['segment_ids']),2)

    def test_source_road_numbers_are_not_treated_as_measurements(self):
        from agent_service import numeric_claim_text
        from types import SimpleNamespace
        adapter=SimpleNamespace(cards={'x':{'name':'测试G60道路','direction':'从Ｓ４到终点'}})
        masked=numeric_claim_text('测试G60道路，从S4到终点，速度999km/h。G99未核验。',{},adapter)
        self.assertNotIn('G60',masked);self.assertNotIn('S4',masked)
        self.assertIn('999km/h',masked);self.assertIn('G99',masked)

    def test_expired_session_has_machine_readable_error(self):
        previous=self.d.agent;self.d.agent=self.agent
        try:
            raw=json.dumps(dict(self.body,session_id='A'*24)).encode();statuses=[]
            body=b''.join(App(self.d)({'REQUEST_METHOD':'POST','PATH_INFO':'/api/agent/chat','CONTENT_TYPE':'application/json',
                'CONTENT_LENGTH':str(len(raw)),'wsgi.input':io.BytesIO(raw)},lambda s,h:statuses.append(s)))
            self.assertTrue(statuses[0].startswith('400'))
            self.assertEqual(json.loads(body)['code'],'SESSION_EXPIRED')
        finally:self.d.agent=previous

if __name__=='__main__':unittest.main()
