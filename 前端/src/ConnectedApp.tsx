import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, RefreshCw, Route, Search, ShieldCheck, X } from 'lucide-react';
import ConnectedMap from './ConnectedMap';
import ConnectedPlot from './ConnectedPlot';
import { request, chatRequest, RequestError, displayTime, LABELS, QUALITY, STEPS } from './connected';
import type { Bootstrap, Detail, RoadEntry, Step, ChatReply } from './connected';
import './connected.css';

const hiddenSampleWarnings = new Set([
  '完整训练样本少于32，模型仅供试验',
  '独立测试样本少于32，效果评估有限',
]);
const COLORS: Record<string, string> = { free: '#20a984', slow: '#e9ae42', congested: '#ed7662', severe: '#bc4664', missing: '#98a3b5' };
function normalizeSearch(value: string) {
  return value.normalize('NFKC').toLowerCase().replace(/\s+/g, '');
}

function preferredSegment(matches: RoadEntry[]) {
  return matches.find(road => road.model_quality === 'held_out_evaluated' && road.model_state === 'ready')
    ?? matches.find(road => road.model_state === 'ready') ?? matches[0];
}

function questionRoad(text: string, roads: RoadEntry[], selected: string | null) {
  const question = normalizeSearch(text);
  const named = roads.filter(road => question.includes(normalizeSearch(road.name)));
  const directed = named.filter(road => road.direction && question.includes(normalizeSearch(road.direction)));
  if (directed.length === 1) return directed[0];
  // A comparison needs the agent to disambiguate. Never carry an unrelated selection into it.
  if (new Set(named.map(road => road.name)).size > 1) return null;
  if (!named.length) return undefined;
  const toward = named.filter(road => {
    const end = normalizeSearch(road.direction).split('到')[1];
    return end && ['往', '到', '向', '至'].some(prefix => question.includes(prefix + end));
  });
  const matches = toward.length ? toward : named;
  return matches.find(road => road.id === selected) ?? preferredSegment(matches);
}

export default function ConnectedApp() {
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [roads, setRoads] = useState<RoadEntry[]>([]);
  const [query, setQuery] = useState('');
  const [id, setId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [step, setStep] = useState<Step>(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [mobile, setMobile] = useState<'data' | 'map'>('data');
  const detailRef = useRef<HTMLElement>(null);
  const connected = boot !== null;
  const [input, setInput] = useState('');
  const [chatRoadId, setChatRoadId] = useState<string | null>(null);
  const [chatBusy, setChatBusy] = useState(false);
  const [chatError, setChatError] = useState('');
  const [chatNotice, setChatNotice] = useState('');
  const detailScope = useRef<string | null>(null);
  const [detailRefreshError, setDetailRefreshError] = useState('');
  const [messages, setMessages] = useState<{role: 'user' | 'assistant'; text: string; reply?: ChatReply}[]>([]);
  const session = useRef<string | null>(null);
  const chatAbort = useRef<AbortController | null>(null);
  const chatRun = useRef(0);
  const chatEnd = useRef<HTMLDivElement>(null);
  const composing = useRef(false);
  const resetChat = () => { setChatRoadId(null); chatRun.current++; chatAbort.current?.abort(); session.current = null; setChatBusy(false); setMessages([]); setChatError(''); setChatNotice(''); };
  const welcome = !id && messages.length === 0;
  const goHome = () => { setQuery(''); setSearchFocus(null); resetChat(); setId(null); setDetail(null); detailScope.current = null; setStep(0); setBusy(false); setDetailRefreshError(''); setError(''); setInput(''); };
  useEffect(() => () => { chatRun.current++; chatAbort.current?.abort(); }, []);
  function focusChatRoad(road: RoadEntry) {
    setQuery('');
    setSearchFocus({ ...road });
    setChatRoadId(road.id);
    setId(road.id);
    setStep(0);
  }

  const sendChat = async () => {
    const text = input.trim();
    if (!text || chatBusy || !boot?.agent_ready) return;
    const question = text.replaceAll('鸿梅南路', '虹梅南路');
    const mentioned = questionRoad(question, roads, id);
    const selected = mentioned === undefined ? id : mentioned?.id ?? null;
    if (mentioned) focusChatRoad(mentioned);
    else setChatRoadId(null);
    const run = ++chatRun.current; const controller = new AbortController(); chatAbort.current = controller;
    setInput(''); setChatBusy(true); setChatError(''); setMobile('data');
    setMessages(old => [...old, { role: 'user', text }]);
    const timer = window.setTimeout(() => controller.abort(), 75000);
    try {
      const body = { text: question, session_id: session.current, selected_segment_id: selected, mode: selected ? 'auto' : 'live' };
      let reply: ChatReply;
      try { reply = await chatRequest(body, controller.signal); }
      catch (e) {
        if (!(e instanceof RequestError) || e.code !== 'SESSION_EXPIRED' || controller.signal.aborted) throw e;
        session.current = null;
        setChatNotice('服务中的旧会话已失效，已重新建立对话；此前上下文不再沿用。');
        setMessages([{ role: 'user', text }]);
        reply = await chatRequest({ ...body, session_id: null }, controller.signal);
      }
      if (run !== chatRun.current) return;
      session.current = reply.session_id;
      setMessages(old => [...old, { role: 'assistant', text: reply.text, reply }]);
      const ids = new Set([...reply.segment_ids, ...reply.cards.map(card => card.id)]);
      if (reply.candidates.length || ids.size > 1) setChatRoadId(null);
      if (ids.size === 1 && !reply.candidates.length) {
        const resolved = roads.find(road => ids.has(road.id));
        if (resolved) focusChatRoad(resolved);
      }
    } catch (e) {
      if (run === chatRun.current) setChatError(controller.signal.aborted ? '问答已取消或超时，请重试。' : (e as Error).message);
    } finally { clearTimeout(timer); if (run === chatRun.current) setChatBusy(false); }
  };
  useEffect(() => {
    const controller = new AbortController();
    Promise.all([request<Bootstrap>('/api/bootstrap', controller.signal), request<{ items: RoadEntry[] }>('/api/roads', controller.signal)])
      .then(([b, r]) => { setBoot(b); setRoads(r.items); setError(''); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [refresh]);
  useEffect(() => {
    if (!id || !connected) return;
    const controller = new AbortController();
    const scope = id;
    if (scope !== detailScope.current) { setDetail(null); detailScope.current = scope; }
    setBusy(true); setError(''); setDetailRefreshError('');
    const params = new URLSearchParams({ mode: 'auto' });
    request<Detail>(`/api/roads/${encodeURIComponent(id)}?${params}`, controller.signal)
      .then(d => { if (controller.signal.aborted) return; setDetail(d); if (!d.forecast.length) setStep(0); setBusy(false); })
      .catch(e => { if (!controller.signal.aborted) { setError(e.message); setDetailRefreshError('刷新失败，以下若有数据则来自上一次成功查询，不是刚更新的路况。'); setBusy(false); } });
    return () => controller.abort();
  }, [id, connected, refresh]);
  useEffect(() => {
    // Poll independently of the five-minute ingestion schedule so a just-missed
    // database update does not leave the page another five minutes behind.
    const refreshVisible = () => {
      if (document.visibilityState === 'visible') setRefresh(x => x + 1);
    };
    const timer = window.setInterval(refreshVisible, 15000);
    document.addEventListener('visibilitychange', refreshVisible);
    window.addEventListener('focus', refreshVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', refreshVisible);
      window.removeEventListener('focus', refreshVisible);
    };
  }, []);
  const latest = messages.at(-1);
  const linked = chatRoadId && chatRoadId === id && !chatError;
  useEffect(() => {
    if (detail?.id) {
      detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [detail?.id]);
  useEffect(() => {
    if (linked) {
      detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else if (messages.length || chatBusy) {
      chatEnd.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    }
  }, [messages, chatBusy, chatError]);
  const [searchFocus, setSearchFocus] = useState<RoadEntry | null>(null);
  const [searchComposing, setSearchComposing] = useState(false);
  const term = normalizeSearch(query);
  const filtered = useMemo(() => roads.filter(road =>
    normalizeSearch(road.name + road.direction + road.section).includes(term)
  ), [roads, term]);
  const searchMatches = filtered.filter(road => road.geometry?.coordinates.length);
  const exact = searchMatches.filter(road => normalizeSearch(road.name) === term);
  const matches = exact.length ? exact : searchMatches;
  const preferred = preferredSegment(matches);

  function locate(road: RoadEntry) {
    choose(road.id, true);
    setSearchFocus({ ...road });
  }

  useEffect(() => {
    if (!term || searchComposing || !preferred || (!exact.length && matches.length !== 1)) return;
    const timer = window.setTimeout(() => locate(preferred), 220);
    return () => window.clearTimeout(timer);
    // Refreshing the same road list must not move the map while the user pans.
  }, [term, searchComposing, preferred?.id, exact.length, matches.length]);

  const target = detail?.forecast.find(p => p.minutes === step);
  const speed = step === 0 ? detail?.latest_observed_speed ?? detail?.speed : target?.speed;
  const state = step === 0 ? detail?.status || 'missing' : target?.status || 'missing';
  const hasChartData = detail?.history.some(p => p.speed !== null) || !!detail?.forecast.length;
  function choose(rid: string, fromSearch = false) {
    setChatRoadId(null);
    chatRun.current++;
    chatAbort.current?.abort();
    setChatBusy(false);
    if (!fromSearch) {
      setQuery('');
      setSearchFocus(null);
    }
    setId(rid);
    setStep(0);
    setMobile('data');
  }
  return <div className="app-shell connected-app">
    <header className="app-header">
      <div className="brand"><span className="brand-symbol"><Route size={24} /></span><span><strong>路见 <small>闵行出行助手</small></strong><span className="brand-caption">MINHANG TRAVEL AGENT</span></span></div>
      <div className="header-search"><Search size={16} /><input aria-label="搜索真实道路" placeholder="搜索道路名称、方向或区段" value={query} onChange={e => { setQuery(e.target.value); setSearchFocus(null); }}
        onCompositionStart={() => setSearchComposing(true)}
        onCompositionEnd={() => setSearchComposing(false)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing && term && preferred) locate(preferred);
        }} /></div>
      <span className="demo-badge">路况展示</span>
      <button className="connected-refresh" onClick={() => setRefresh(x => x + 1)} aria-label="刷新数据"><RefreshCw size={17} /></button>
    </header>
    <main className="workspace">
      <div className="workspace-bar"><div className="workspace-title"><span className="workspace-tab"><Activity size={16} />道路与预测</span></div>
        <div className="scene-settings"><span className="scene-time">5 分钟间隔 · 30 分钟预测</span></div></div>
      <div className="connected-agent-notice"><ShieldCheck size={15} />{boot?.agent_notice || '正在连接驱动程序…'}</div>
      {boot && boot.road_count === 0 && <div className="connected-warning" role="status">尚未导入道路区段。</div>}
      {error && <div className="connected-error" role="alert">连接失败：{error}。请检查驱动是否启动。<button onClick={() => setRefresh(x => x + 1)}>重试</button></div>}
      <div className="mobile-switch"><button className={mobile === 'data' ? 'active' : ''} onClick={() => setMobile('data')}>道路数据</button><button className={mobile === 'map' ? 'active' : ''} onClick={() => setMobile('map')}>查看地图</button></div>
      <div className={`workbench connected-workbench show-${mobile}`}>
        <section className={`chat-panel connected-data ${welcome ? 'is-welcome' : ''}`} aria-label="出行助手与道路详情">
          <div className="chat-panel-header"><strong><Route size={17} /> {id ? '所选道路' : '路见 · 出行助手'}</strong>{(id || messages.length > 0) && <button className="connected-home" onClick={goHome} aria-label="返回欢迎页"><X size={15} />返回首页</button>}</div>
          <div className="chat-scroll connected-scroll">
            {busy && <div role="status" className="connected-note">{detail ? '正在更新，暂显示上次查询结果…' : '正在读取区段数据…'}</div>}
            {detailRefreshError && <div className="connected-warning" role="alert">{detailRefreshError}</div>}
            {welcome && <div className="connected-welcome" aria-label="路见欢迎页"><span className="welcome-route-mark"><Route size={36} strokeWidth={1.8} /></span><span className="welcome-wordmark">路见</span><h1>看看路况，再从容出发。</h1><p>和路见聊聊出行，或在地图上选一段路。</p></div>}
            {detail && <article ref={detailRef} className="connected-detail" aria-label="所选道路详情">
              <div className="detail-heading"><h2>{detail.name}</h2><span className={`status-badge ${state}`}>{LABELS[state]}</span></div>
              <p>{detail.direction}</p>
              {linked && detail.id === chatRoadId && <div className="connected-agent-notice" role="status">
                <p>{chatBusy ? '正在查询该路段…' : latest?.text}</p>
              </div>}
              <div className="detail-metrics"><div><span>{step ? `预测起点 +${step} 分钟` : '采集速度'}</span><strong>{speed == null ? '—' : speed.toFixed(step ? 2 : 1)}<small>km/h</small></strong></div>
                <div><span>输入窗口</span><strong>{detail.window_steps ?? '—'}<small>步</small></strong></div></div>
              {target && <p className="connected-note">预测目标：{displayTime(target.target_at)}</p>}
              {detail.warnings.filter(w => !hiddenSampleWarnings.has(w)).map(w => <p key={w} className="connected-warning" role="status">{w}</p>)}
              {detail.forecast_state !== 'available' && <p className="connected-note">{LABELS[detail.forecast_state] || detail.forecast_state} · {QUALITY[detail.model_quality || ''] || '模型质量暂无信息'}</p>}
              {detail.forecast.length > 0 && <div className="connected-steps" aria-label="查看时距">{STEPS.map(h => <button key={h} className={step === h ? 'active' : ''} onClick={() => setStep(h)}>{h ? `+${h}分` : '采集'}</button>)}</div>}
              {hasChartData ? <ConnectedPlot key={detail.id} detail={detail} step={step} onSelect={setStep} /> : <div className="connected-chart-empty" role="status">该区段暂无可用的速度观测。</div>}
              <div className="connected-forecast-values">{detail.forecast.map(p => <button className={step === p.minutes ? 'active' : ''} key={p.minutes} onClick={() => setStep(p.minutes)}><span>+{p.minutes} 分钟</span><strong>{p.speed.toFixed(2)} km/h</strong><span>{LABELS[p.status]}</span></button>)}</div>

            </article>}
            <section className="connected-conversation" aria-label="路见问答记录">
              {messages.map((m, i) => <article className={`connected-chat-message ${m.role}`} key={i}>
                <strong>{m.role === 'user' ? '你' : '路见'}</strong><p>{m.text}</p>
                {m.reply && <div className="connected-chat-evidence">
                  {m.reply.candidates?.map(c => <button className="connected-candidate" key={c.id} onClick={() => { const road = roads.find(r => r.id === c.id); if (road) { setQuery(''); locate(road); } }}>选择 {c.name} · {c.direction}</button>)}
                  <span>回答参考时间：{displayTime(m.reply.reference_at)}</span>
                  {m.reply.cards.map(c => <div key={c.id}><b>{c.name} · {c.direction}</b><span>采集：{displayTime(c.observed_at)} · {c.speed == null ? '当前数据不可用' : `${c.speed.toFixed(1)} km/h`}</span>{c.forecast.length > 0 && <span>六步速度：{c.forecast.map(p => `${p.minutes}分 ${p.speed.toFixed(1)}`).join(' / ')} km/h</span>}</div>)}
                  <span>数据查询 {m.reply.tool_calls.length} 次 · 证据 {m.reply.evidence_ids.length} 项{m.reply.guarded ? ' · 已应用数据可靠性保护' : ''}</span>
                </div>}
              </article>)}
              {chatBusy && <p role="status">路见正在查询数据并整理回答…</p>}
              {chatNotice && <p role="status">{chatNotice}</p>}
              {chatError && <p role="alert" className="connected-error">{chatError}</p>}
              <div ref={chatEnd} />
            </section>
          </div>
          <form className="connected-composer" onSubmit={e => { e.preventDefault(); void sendChat(); }}>
            <textarea aria-label="向路见提问" placeholder={boot?.agent_ready ? '询问路况、未来走势或交通知识…' : '请先检查 Agent 配置或密钥，再刷新页面'} value={input} maxLength={2000} onChange={e => setInput(e.target.value)}
              onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
              onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !composing.current && !e.nativeEvent.isComposing) { e.preventDefault(); void sendChat(); } }} />
            <div className="connected-chat-actions"><button type="button" onClick={resetChat}>新对话</button><span>{id ? '围绕当前选中区段回答' : '可先提问，或选择具体区段'}</span><button type="submit" disabled={chatBusy || !input.trim() || !boot?.agent_ready}>{chatBusy ? '处理中…' : '发送'}</button></div>
          </form>
        </section>
        <section className="map-panel"><ConnectedMap roads={filtered} allRoads={roads} searchFocus={searchFocus} onShowAll={() => { setQuery(''); setSearchFocus(null); }} selectedId={id} onSelect={choose} detail={detail} color={COLORS[state]} /></section>
      </div>
      <footer className="workspace-footer"><span>预测以各区段采集时间所在的五分钟时段为起点</span><span>路见 LUJIAN</span></footer>
    </main>
  </div>;
}
