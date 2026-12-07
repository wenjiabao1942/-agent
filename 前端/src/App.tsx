import { useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { ArrowUp, ArrowUpRight, ArrowRight, Bot, Check, ChevronDown, ChevronRight, Clock3, CloudOff, Compass, CornerDownLeft, ExternalLink, Map as MapIcon, MapPin, MessageSquare, Plus, Search, ShieldCheck, Sparkles, ThumbsDown, ThumbsUp, TrendingUp, X, Route, CircleHelp, Navigation2, Activity } from 'lucide-react';
import TrafficMap from './components/TrafficMap';
import ForecastChart from './components/ForecastChart';
import { trafficService, STATUS, getStatus, speedAt } from './services/traffic';
import { agentService } from './services/agent';
import { SCENARIOS } from './data/scenarios';
import type { AgentResponse, Horizon, Message, RoadDetail, Scenario } from './types';

interface State { scenario: Scenario; selectedId: string | null; horizon: Horizon; messages: Message[] }
type Action = { type: 'select'; id: string | null } | { type: 'horizon'; value: Horizon } | { type: 'message'; value: Message } | { type: 'reset'; scenario?: Scenario };
const initialState: State = { scenario: 'peak', selectedId: null, horizon: 0, messages: [] };
function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'select': return { ...state, selectedId: action.id };
    case 'horizon': return { ...state, horizon: action.value };
    case 'message': return { ...state, messages: [...state.messages, action.value] };
    case 'reset': return action.scenario ? { ...state, scenario: action.scenario, horizon: 0, messages: [] } : { ...initialState, scenario: state.scenario };
  }
}

function Brand({ small = false }: { small?: boolean }) {
  return <span className={`brand-symbol ${small ? 'small' : ''}`}><Route size={small ? 19 : 24} strokeWidth={2.1} /><span /></span>;
}
function RoadCard({ road, horizon, onSelect, selected }: { road: RoadDetail; horizon: Horizon; onSelect: (id: string) => void; selected: boolean }) {
  const speed = speedAt(road, horizon);
  const status = getStatus(speed, road.freeSpeed);
  return <button className={`road-card ${selected ? 'selected' : ''}`} onClick={() => onSelect(road.id)} aria-label={`查看${road.name}${road.direction}`}>
    <span className="road-card-symbol"><Navigation2 size={17} /></span>
    <span className="road-card-name"><strong>{road.name}<small>{road.direction}</small></strong><span>{road.section}</span></span>
    <span className="road-card-speed"><strong>{speed ?? '—'}<small>km/h</small></strong><span className={`status-text ${status}`}><i />{STATUS[status].label}</span></span><ChevronRight size={15} className="muted" />
  </button>;
}
function HorizonTabs({ horizon, setHorizon }: { horizon: Horizon; setHorizon: (h: Horizon) => void }) {
  return <div className="forecast-tabs">{([15, 30, 60] as const).map(h => <button key={h} className={horizon === h ? 'active' : ''} onClick={() => setHorizon(h)}>{h} 分钟</button>)}</div>;
}
function AnswerText({ message, horizon }: { message: AgentResponse; horizon: Horizon }) {
  const text = useMemo(() => {
    if (message.intent !== 'forecast' || message.horizon === horizon || message.roadIds.length !== 1) return message.text;
    const road = trafficService.listRoads().find(r => r.id === message.roadIds[0]);
    if (!road) return message.text;
    return agentService.ask({ text: `${road.name}${horizon ? `未来${horizon}分钟` : '当前路况'}`, roadId: road.id, scenario: message.scenario, horizon }).text;
  }, [message, horizon]);
  return <p className="answer-text">{text}</p>;
}
function AnswerCards({ message, selectedId, onSelect, horizon, setHorizon, feedback, onFeedback }: { message: AgentResponse; selectedId: string | null; onSelect: (id: string) => void; horizon: Horizon; setHorizon: (h: Horizon) => void; feedback: Record<string, string>; onFeedback: (key: string, value: string) => void }) {
  const roads = message.roadIds.map(id => trafficService.getRoad(id, message.scenario)).filter((r): r is RoadDetail => !!r);
  if (!roads.length) return null;
  const road = roads[0];
  return <div className="answer-cards">
    {message.intent === 'clarify' ? <div className="choose-roads">{roads.map(r => <button key={r.id} onClick={() => onSelect(r.id)}><MapPin size={13} />{r.name}<ArrowUpRight size={12} /></button>)}</div> :
      <div className="road-results">{roads.map(r => <RoadCard key={r.id} road={r} horizon={horizon} selected={selectedId === r.id} onSelect={onSelect} />)}</div>}
    {road.quality === 'missing' && roads.length === 1 && <div className="answer-quality"><CloudOff size={16} /><div><strong>当前状态未知 · 暂停预测</strong><p>{road.qualityNote}</p></div></div>}
    {message.intent === 'forecast' && road.quality !== 'missing' && <section className="answer-panel"><div className="answer-panel-title"><span><TrendingUp size={15} />未来通行趋势</span><HorizonTabs horizon={horizon} setHorizon={setHorizon} /></div><ForecastChart road={road} horizon={horizon} /><div className="forecast-values">{road.forecast.map(p => <button key={p.minutes} className={horizon === p.minutes ? 'active' : ''} onClick={() => setHorizon(p.minutes)}><span>{p.minutes} 分钟后</span><strong>{p.speed}<small>km/h</small></strong><span>{p.low}–{p.high} km/h</span></button>)}</div><p className="card-note">虚线为模拟预测，阴影为演示区间，未经统计校准。</p></section>}
    {message.intent === 'diagnosis' && <section className="answer-panel diagnosis-panel"><div className="answer-panel-title"><span><Activity size={15} />诊断依据</span><span className="evidence-label">证据可查看</span></div>{road.evidence.map((e, i) => <div className="evidence-row" key={i}><span className={`evidence-icon ${e.kind}`}><Check size={12} /></span><div><strong>{e.label}<small>{e.kind === 'observation' ? '模拟观测' : '待核验推测'}</small></strong><p>{e.value}</p></div></div>)}<div className="confidence-note"><ShieldCheck size={13} />诊断可信度：{road.quality === 'missing' ? '不足以判断' : '演示级，尚未经实测验证'}</div></section>}
    {message.intent === 'advice' && <section className="answer-panel advice-panel"><div className="answer-panel-title"><span><Compass size={15} />给你的出行建议</span></div>{road.advice.map((a, i) => <div className="advice-item" key={i}><span className="advice-number">0{i + 1}</span><div><h4>{a.title}</h4><p>{a.detail}</p><details><summary>查看依据与适用条件<ChevronDown size={11} /></summary><p><b>依据：</b>{a.evidence}</p><p><b>适用条件：</b>{a.condition}</p><p><b>限制：</b>预测可能偏离实际，出发前请核实最新路况。</p></details></div></div>)}<div className="feedback-row"><span>{feedback[message.id] ? '已记录本次演示反馈，谢谢' : '这条建议对你有帮助吗？'}</span><button aria-label="有帮助" aria-pressed={feedback[message.id] === 'yes'} onClick={() => onFeedback(message.id, 'yes')}><ThumbsUp size={13} /></button><button aria-label="无帮助" aria-pressed={feedback[message.id] === 'no'} onClick={() => onFeedback(message.id, 'no')}><ThumbsDown size={13} /></button></div></section>}
  </div>;
}
function HelpDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (open) ref.current?.showModal(); else ref.current?.close(); }, [open]);
  return <dialog ref={ref} className="help-dialog" onCancel={onClose} onClick={e => { if (e.target === e.currentTarget) onClose(); }}><div className="help-head"><Brand /><button aria-label="关闭使用指南" onClick={onClose}><X size={20} /></button></div><span className="eyebrow">A LITTLE GUIDE</span><h2>和路见一起，从容出发。</h2><p>这是一个无需后端或大模型 Key 的出行 Agent 交互演示。</p><ol><li><strong>从一个问题开始</strong><span>输入道路名，询问当前路况、未来走势、拥堵原因或出行建议。</span></li><li><strong>让回答与地图对应</strong><span>点击回答里的道路卡片定位地图，也可以点击地图路段后继续追问。</span></li><li><strong>切换场景，观察变化</strong><span>体验早高峰、逐步恢复和数据缺失；切换场景会开启新对话，避免混淆时间。</span></li></ol><div className="help-notice"><ShieldCheck size={19} /><span>真实地图底图，模拟路况与诊断。数据不代表实际交通，不提供导航、到达时间或交通控制。</span></div><a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">底图与道路几何 © OpenStreetMap contributors · ODbL <ExternalLink size={12} /></a><button className="primary-button" onClick={onClose}>开始探索<ArrowRight size={15} /></button></dialog>;
}

export default function App() {
  const [state, dispatch] = useReducer(reducer, initialState);
  const [input, setInput] = useState('');
  const [search, setSearch] = useState('');
  const [searchOpen, setSearchOpen] = useState(false);
  const [help, setHelp] = useState(false);
  const [mobileView, setMobileView] = useState<'chat' | 'map'>('chat');
  const [processing, setProcessing] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<Record<string, string>>({});
  const [toast, setToast] = useState('');
  const runRef = useRef(0);
  const busyRef = useRef(false);
  const composing = useRef(false);
  const searchRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const scene = SCENARIOS[state.scenario];
  const roads = useMemo(() => trafficService.getOverview(state.scenario), [state.scenario]);
  const selected = roads.find(r => r.id === state.selectedId);
  const filteredRoads = roads.filter(r => r.name.includes(search.trim()) || r.direction.includes(search.trim()));
  const congestedCount = roads.filter(r => r.status === 'congested' || r.status === 'severe').length;
  const showWelcome = state.messages.length === 0;
  const select = (id: string | null) => dispatch({ type: 'select', id });
  const setHorizon = (value: Horizon) => dispatch({ type: 'horizon', value });
  useEffect(() => {
    const outside = (e: MouseEvent) => { if (!searchRef.current?.contains(e.target as Node)) setSearchOpen(false); };
    document.addEventListener('mousedown', outside);
    return () => document.removeEventListener('mousedown', outside);
  }, []);
  useEffect(() => {
    if (state.messages.length || processing !== null) endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    else endRef.current?.closest('.chat-scroll')?.scrollTo({ top: 0 });
  }, [state.messages, processing]);
  useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(''), 2800); return () => clearTimeout(timer); }, [toast]);
  useEffect(() => () => { runRef.current++; }, []);
  const reset = (scenario?: Scenario) => {
    runRef.current++; busyRef.current = false; setProcessing(null); setInput(''); setFeedback({});
    dispatch({ type: 'reset', scenario });
    if (scenario) setToast(`已切换至「${SCENARIOS[scenario].name}」，对话已重置`);
  };
  const send = async (question: string) => {
    const text = question.trim();
    if (!text || busyRef.current) return;
    busyRef.current = true;
    const run = ++runRef.current;
    setInput(''); setMobileView('chat');
    dispatch({ type: 'message', value: { id: crypto.randomUUID(), role: 'user', text } });
    const response = agentService.ask({ text, roadId: state.selectedId, scenario: state.scenario, horizon: state.horizon });
    for (let i = 0; i < 3; i++) {
      if (run !== runRef.current) return;
      setProcessing(i);
      await new Promise(resolve => window.setTimeout(resolve, 300 + i * 130));
    }
    if (run !== runRef.current) return;
    if (response.roadIds.length === 1) select(response.roadIds[0]);
    if (response.intent !== 'unsupported' && response.intent !== 'clarify') setHorizon(response.horizon);
    dispatch({ type: 'message', value: response });
    setProcessing(null); busyRef.current = false;
    inputRef.current?.focus({ preventScroll: true });
  };
  const chooseSearch = (id: string) => { select(id); setSearch(''); setSearchOpen(false); setMobileView('map'); };
  return <div className="app-shell">
    <header className="app-header">
      <a className="brand" href="#" aria-label="路见首页" onClick={e => { e.preventDefault(); reset(); }}><Brand /><span><strong>路见<span className="brand-separator">/</span><small>闵行出行助手</small></strong><span className="brand-caption">MINHANG TRAVEL AGENT</span></span></a>
      <div className="header-search" ref={searchRef}><Search size={16} /><input aria-label="搜索道路" placeholder="搜索道路，了解沿途路况" value={search} onChange={e => { setSearch(e.target.value); setSearchOpen(true); }} onFocus={() => setSearchOpen(true)} onKeyDown={e => { if (e.key === 'Escape') setSearchOpen(false); if (e.key === 'Enter' && filteredRoads[0]) chooseSearch(filteredRoads[0].id); }} role="combobox" aria-expanded={searchOpen} aria-controls="road-search-results" /><span className="search-key"><CornerDownLeft size={11} /></span>{searchOpen && <div className="search-results" id="road-search-results" role="listbox"><span className="search-caption">{search ? '匹配的试点道路' : '探索试点道路'}</span>{filteredRoads.length ? filteredRoads.map(r => <button role="option" aria-selected={state.selectedId === r.id} key={r.id} onClick={() => chooseSearch(r.id)}><MapPin size={14} /><span>{r.name}<small>{r.direction}</small></span><span className={`status-text ${r.status}`}>{STATUS[r.status].label}</span></button>) : <p>没有匹配道路，试试七莘路、吴中路或漕宝路。</p>}</div>}</div>
      <div className="header-actions"><span className="demo-badge"><i />演示模式</span><span className="header-divider" /><button className="help-button" onClick={() => setHelp(true)}><CircleHelp size={16} /><span>使用指南</span></button><span className="user-avatar">访</span></div>
    </header>
    <main className="workspace">
      <div className="workspace-bar"><div className="workspace-title"><span className="workspace-tab"><Sparkles size={16} />出行助手</span><button onClick={() => send('现在有哪些道路比较堵？')} disabled={processing !== null}><MapIcon size={15} />路况总览</button></div><div className="scene-settings"><span className="scene-time"><Clock3 size={13} />{scene.date} <b>{scene.time}</b><small>场景时间</small></span><div className="scenario-select"><i /><select aria-label="切换演示场景" value={state.scenario} onChange={e => reset(e.target.value as Scenario)}>{Object.entries(SCENARIOS).map(([id, s]) => <option key={id} value={id}>{s.name}</option>)}</select><ChevronDown size={12} /></div></div></div>
      <div className="mobile-switch"><button className={mobileView === 'chat' ? 'active' : ''} onClick={() => setMobileView('chat')}><MessageSquare size={15} />与 Agent 对话</button><button className={mobileView === 'map' ? 'active' : ''} onClick={() => setMobileView('map')}><MapIcon size={15} />查看地图{selected && <i />}</button></div>
      <div className={`workbench mobile-${mobileView}`}>
        <section className="chat-panel" aria-label="出行问答">
          <div className="chat-panel-header"><div><span className="agent-online"><Brand small /></span><div><strong>路见 Agent</strong><span><i />让每一次出发更有把握</span></div></div><button aria-label="开启新对话" title="开启新对话" onClick={() => reset()}><Plus size={15} /><span>新对话</span></button></div>
          <div className="chat-scroll">
            {showWelcome ? <div className="welcome"><div className="welcome-art"><div className="art-orbit orbit-one" /><div className="art-orbit orbit-two" /><span className="art-pin"><Navigation2 size={29} fill="currentColor" strokeWidth={1.4} /></span><span className="art-spark one">✦</span><span className="art-spark two">✦</span><span className="art-dot" /></div><span className="eyebrow">YOUR EVERYDAY TRAVEL COMPANION</span><h1>看看路况，<br />再从容出发<span>。</span></h1><p className="welcome-description">你好，我是路见。想知道哪里堵、何时走？<br />问问我，让沿途路况一目了然。</p>
              <div className="welcome-stats"><div><span className="stat-icon blue"><Route size={16} /></span><span><strong>5<small>条</small></strong><span>试点道路覆盖</span></span></div><span className="stat-divider" /><div><span className="stat-icon mint"><Activity size={16} /></span><span><strong>{congestedCount}<small>条</small></strong><span>当前模拟拥堵</span></span></div><span className="stat-divider" /><div><span className="stat-icon violet"><Clock3 size={16} /></span><span><strong>60<small>min</small></strong><span>未来趋势预判</span></span></div></div>
              <div className="section-label"><span>从这些问题开始</span><Sparkles size={12} /></div>
              <div className="starter-questions">{[{ icon: <MapIcon size={17} />, title: '现在有哪些道路比较堵？', sub: '快速掌握试点道路的通行情况', question: '现在有哪些道路比较堵？', color: 'blue' }, { icon: <TrendingUp size={17} />, title: '七莘路半小时后会好一些吗？', sub: '看看未来 30 分钟的通行趋势', question: '七莘路半小时后会好一些吗？', color: 'mint' }, { icon: <Compass size={17} />, title: '为什么堵，出行该注意什么？', sub: '了解原因，获取有依据的建议', question: selected ? `解释一下${selected.name}拥堵的原因` : '解释一下这段路拥堵的原因', color: 'violet' }].map(item => <button key={item.title} onClick={() => send(item.question)}><span className={`question-icon ${item.color}`}>{item.icon}</span><span><strong>{item.title}</strong><small>{item.sub}</small></span><ArrowUpRight size={16} /></button>)}</div>
              <div className="section-label roads-section-label"><span><span className="small-dot" />值得关注的道路</span><button onClick={() => send('查看所有道路路况总览')}>查看全部<ArrowRight size={11} /></button></div><div className="welcome-roads">{[roads[0], roads[3]].map(r => <RoadCard key={r.id} road={r} horizon={state.horizon} selected={state.selectedId === r.id} onSelect={select} />)}</div><div className="welcome-foot"><ShieldCheck size={12} />真实底图 · 模拟路况 · 每条建议有依据</div>
            </div> : <div className="conversation"><div className="conversation-date"><span />{scene.time} · {scene.name} · 模拟数据<span /></div>{state.messages.map(m => m.role === 'user' ? <div className="user-message" key={m.id}><div>{m.text}</div><span className="message-avatar">你</span></div> : <article className="assistant-message" key={m.id}><div className="assistant-author"><Brand small /><strong>路见</strong><span>演示 Agent</span></div><AnswerText message={m} horizon={state.horizon} /><AnswerCards message={m} selectedId={state.selectedId} onSelect={select} horizon={state.horizon} setHorizon={setHorizon} feedback={feedback} onFeedback={(key, value) => setFeedback(f => ({ ...f, [key]: value }))} /><div className="answer-footer"><ShieldCheck size={11} />模拟数据 · 仅作出行参考</div></article>)}</div>}
            {processing !== null && <div className="processing" role="status"><span className="processing-icon"><Bot size={17} /></span><div><strong>正在整理模拟数据<span className="thinking-dots">•••</span></strong><div>{['查询路段', '读取预测', '整理建议'].map((step, i) => <span className={processing >= i ? 'done' : ''} key={step}>{processing > i ? <Check size={10} /> : <i />}{step}{i < 2 && <ChevronRight size={10} />}</span>)}</div></div></div>}
            <div ref={endRef} />
          </div>
          <div className="composer-area">{selected && <div className="context-strip"><span><MapPin size={12} />正在关注 <b>{selected.name} · {selected.direction}</b></span><button aria-label="清除道路上下文" onClick={() => select(null)}><X size={12} /></button></div>}{selected && <div className="followup-chips">{['预测走势', '为什么堵', '出行建议'].map(q => <button key={q} disabled={processing !== null} onClick={() => send(q)}>{q}<ArrowUpRight size={11} /></button>)}</div>}<form className={`composer ${processing !== null ? 'is-processing' : ''}`} onSubmit={e => { e.preventDefault(); void send(input); }}><textarea ref={inputRef} aria-label="向出行助手提问" placeholder="问问路况、未来走势或出行建议…" value={input} maxLength={500} rows={2} onChange={e => setInput(e.target.value)} onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !composing.current && !e.nativeEvent.isComposing) { e.preventDefault(); void send(input); } }} /><div className="composer-bottom"><span><Sparkles size={13} />路见 Agent <span className="composer-shortcut">Enter 发送</span></span><button type="submit" disabled={!input.trim() || processing !== null} aria-label="发送问题"><ArrowUp size={17} /></button></div></form><p className="composer-disclaimer"><ShieldCheck size={11} />基于模拟数据的出行参考，不提供实时导航</p></div>
        </section>
        <TrafficMap roads={roads} selectedId={state.selectedId} horizon={state.horizon} scenario={state.scenario} onSelect={select} onHorizon={setHorizon} onAsk={q => void send(q)} visible={mobileView === 'map' || typeof window !== 'undefined' && window.innerWidth > 800} />
      </div>
      <footer className="workspace-footer"><span><i />系统就绪 <span className="footer-divider">/</span> {scene.description}</span><span>路见 LUJIAN<span className="footer-divider">·</span>让城市出行更从容</span></footer>
    </main>
    {toast && <div className="toast" role="status"><Check size={15} />{toast}</div>}
    <HelpDialog open={help} onClose={() => setHelp(false)} />
  </div>;
}
