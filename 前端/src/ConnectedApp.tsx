import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, RefreshCw, Route, Search, ShieldCheck, X } from 'lucide-react';
import ConnectedMap from './ConnectedMap';
import ConnectedPlot from './ConnectedPlot';
import { request, chatRequest, RequestError, displayTime, LABELS, QUALITY, STEPS } from './connected';
import type { Bootstrap, Detail, RoadEntry, Step, ChatReply } from './connected';
import './connected.css';

const COLORS: Record<string, string> = { free: '#20a984', slow: '#e9ae42', congested: '#ed7662', severe: '#bc4664', missing: '#98a3b5' };
export default function ConnectedApp() {
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [roads, setRoads] = useState<RoadEntry[]>([]);
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<'live' | 'replay'>('live');
  const [historicalAt, setHistoricalAt] = useState<string | null>(null);
  const [id, setId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [step, setStep] = useState<Step>(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [mobile, setMobile] = useState<'data' | 'map'>('data');
  const [report, setReport] = useState<{ metrics: { minutes: number; n: number; mae_kmh: number; baseline_mae_kmh: number }[] } | null>(null);
  const [showReport, setShowReport] = useState(false);
  const detailRef = useRef<HTMLElement>(null);
  const replayAt = historicalAt ?? boot?.replay_at ?? null;
  const connected = boot !== null;
  const [input, setInput] = useState('');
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
  const resetChat = () => { chatRun.current++; chatAbort.current?.abort(); session.current = null; setChatBusy(false); setMessages([]); setChatError(''); setChatNotice(''); };
  const welcome = !id && messages.length === 0;
  const goHome = () => { resetChat(); setId(null); setDetail(null); detailScope.current = null; setStep(0); setBusy(false); setDetailRefreshError(''); setError(''); setInput(''); setHistoricalAt(null); };
  useEffect(() => () => { chatRun.current++; chatAbort.current?.abort(); }, []);
  useEffect(() => { if (messages.length || chatBusy) chatEnd.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [messages, chatBusy]);
  const sendChat = async () => {
    const text = input.trim();
    if (!text || chatBusy || !boot?.agent_ready) return;
    if (mode === 'replay' && !replayAt) { setChatError('尚未导入观测，无法使用历史回放。'); return; }
    const run = ++chatRun.current; const controller = new AbortController(); chatAbort.current = controller;
    setInput(''); setChatBusy(true); setChatError(''); setMobile('data');
    setMessages(old => [...old, { role: 'user', text }]);
    const timer = window.setTimeout(() => controller.abort(), 75000);
    try {
      const body = { text, session_id: session.current, selected_segment_id: id, mode, ...(mode === 'replay' ? { at: replayAt } : {}) };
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
      // Chat keeps its evidence cards; full road details open only after a map selection.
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
    if (mode === 'replay' && !replayAt) { setDetail(null); setBusy(false); return; }
    const controller = new AbortController();
    const scope = `${id}:${mode}:${mode === 'replay' ? replayAt : 'live'}`;
    if (scope !== detailScope.current) { setDetail(null); detailScope.current = scope; }
    setBusy(true); setError(''); setDetailRefreshError('');
    const params = new URLSearchParams({ mode });
    if (mode === 'replay' && replayAt) params.set('at', replayAt);
    request<Detail>(`/api/roads/${encodeURIComponent(id)}?${params}`, controller.signal)
      .then(d => { setDetail(d); setBusy(false); })
      .catch(e => { if (!controller.signal.aborted) { setError(e.message); setDetailRefreshError('刷新失败，以下若有数据则来自上一次成功查询，不是刚更新的路况。'); setBusy(false); } });
    return () => controller.abort();
  }, [id, mode, replayAt, connected, refresh]);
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
  useEffect(() => { if (detail) detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, [detail?.id, mode]);
  const filtered = useMemo(() => roads.filter(r => `${r.name} ${r.direction} ${r.section}`.includes(query.trim())), [roads, query]);
  const target = detail?.forecast.find(p => p.minutes === step);
  const speed = step === 0 ? detail?.latest_observed_speed ?? detail?.speed : target?.speed;
  const state = step === 0 ? detail?.status || 'missing' : target?.status || 'missing';
  const historicalOnly = detail?.mode === 'live' && detail.observed_at !== null &&
    Date.parse(detail.reference_at) - Date.parse(detail.observed_at) >= 900000;
  const hasChartData = detail?.history.some(p => p.speed !== null) || !!detail?.forecast.length;
  const choose = (rid: string) => { chatRun.current++; chatAbort.current?.abort(); setChatBusy(false); setId(rid); setStep(0); setMobile('data'); setHistoricalAt(null); };
  const loadReport = async () => { setShowReport(true); try { setReport(await request('/api/backtest/latest')); } catch (e) { setError((e as Error).message); } };
  return <div className="app-shell connected-app">
    <header className="app-header">
      <div className="brand"><span className="brand-symbol"><Route size={24} /></span><span><strong>路见 <small>闵行出行助手</small></strong><span className="brand-caption">MINHANG TRAVEL AGENT</span></span></div>
      <div className="header-search"><Search size={16} /><input aria-label="搜索真实道路" placeholder="搜索道路名称、方向或区段" value={query} onChange={e => setQuery(e.target.value)} /></div>
      <span className="demo-badge">{mode === 'live' ? '真实数据接入' : '历史回测模式'}</span>
      <button className="connected-refresh" onClick={() => setRefresh(x => x + 1)} aria-label="刷新数据"><RefreshCw size={17} /></button>
    </header>
    <main className="workspace">
      <div className="workspace-bar"><div className="workspace-title"><span className="workspace-tab"><Activity size={16} />道路与预测</span></div>
        <div className="scene-settings"><span className="scene-time">{mode === 'replay' && boot ? displayTime(replayAt) : '实时查询，五分钟更新'}</span>
          <select aria-label="数据查看模式" value={mode} onChange={e => { resetChat(); setMode(e.target.value as 'live' | 'replay'); setStep(0); setHistoricalAt(null); }}>
            <option value="live">实时路况</option><option value="replay" disabled={!boot?.replay_at}>历史回测</option>
          </select><button className="connected-report-button" onClick={() => void loadReport()}>回测摘要</button></div></div>
      <div className="connected-agent-notice"><ShieldCheck size={15} />{boot?.agent_notice || '正在连接驱动程序…'}</div>
      {boot && boot.observation_count === 0 && <div className="connected-warning" role="status">尚未导入观测数据，当前没有可用路况，历史回放暂不可用。</div>}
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
              <p>{detail.direction}</p><p className="connected-note">{mode === 'replay' ? '回测参考时间' : '查询时间'}：{displayTime(detail.reference_at)}</p>
              <div className="detail-metrics"><div><span>{step ? `预测起点 +${step} 分钟` : '最新采集速度'}</span><strong>{speed == null ? '—' : speed.toFixed(1)}<small>km/h</small></strong></div>
                <div><span>输入窗口</span><strong>{detail.window_steps ?? '—'}<small>步</small></strong></div></div>
              <p className="connected-note">实际采集时间：{displayTime(detail.observed_at)}</p>
              {historicalOnly && <div className="connected-history-notice" role="status"><strong>数据库有历史记录，但当前实时数据已过期。</strong><p>最新记录：{displayTime(detail.observed_at)}；本次查询：{displayTime(detail.reference_at)}。实时视图不会将旧记录作为当前路况。</p>{(detail.historical_at || detail.observed_at) && <button onClick={() => { resetChat(); setHistoricalAt(detail.historical_at || detail.observed_at); setMode('replay'); setStep(0); }}>查看历史回放</button>}</div>}
              {target && <p className="connected-note">预测目标：{displayTime(target.target_at)}</p>}
              {detail.warnings.filter(w => !historicalOnly || !w.includes('数据更新或历史输入异常')).map(w => <p key={w} className="connected-warning" role="status">{w}</p>)}
              <p className="connected-note">{LABELS[detail.forecast_state] || detail.forecast_state} · {QUALITY[detail.model_quality || ''] || '模型质量暂无信息'}</p>
              <div className="connected-steps" aria-label="查看时距">{STEPS.map(h => <button key={h} className={step === h ? 'active' : ''} onClick={() => setStep(h)}>{h ? `+${h}分` : '当前'}</button>)}</div>
              {hasChartData ? <><ConnectedPlot detail={detail} step={step} /><p className="connected-note">灰线：历史采集；蓝色虚线：固定模型预测。缺失不补零，无预测置信区间。</p></> : <div className="connected-chart-empty" role="status">当前查询时段没有可绘制的观测或预测。{mode === 'live' ? '可切换历史回放查看已存数据。' : '该区段在此回放时刻可能没有记录，请核对区段与时间。'}</div>}
              <div className="connected-forecast-values">{detail.forecast.map(p => <button className={step === p.minutes ? 'active' : ''} key={p.minutes} onClick={() => setStep(p.minutes)}><span>+{p.minutes} 分钟</span><strong>{p.speed.toFixed(1)} km/h</strong><span>{LABELS[p.status]}</span></button>)}</div>
              <p className="connected-note">{detail.reason_notice}</p><p className="connected-note">TTI、拥堵持续时间等未提供的指标暂不显示。</p>
            </article>}
            <section className="connected-conversation" aria-label="路见问答记录">
              {messages.map((m, i) => <article className={`connected-chat-message ${m.role}`} key={i}>
                <strong>{m.role === 'user' ? '你' : '路见'}</strong><p>{m.text}</p>
                {m.reply && <div className="connected-chat-evidence">
                  {m.reply.candidates?.map(c => <button className="connected-candidate" key={c.id} onClick={() => choose(c.id)}>选择 {c.name} · {c.direction}</button>)}
                  <span>{m.reply.data_mode === 'replay' ? '历史参考时间' : '回答参考时间'}：{displayTime(m.reply.reference_at)}</span>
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
        <section className="map-panel"><ConnectedMap roads={filtered} selectedId={id} onSelect={choose} detail={detail} color={COLORS[state]} /></section>
      </div>
      <footer className="workspace-footer"><span>{mode === 'replay' ? '历史回测数据，不代表今天实时路况' : '数据中断或历史窗口异常时暂停判断'}</span><span>路见 LUJIAN · 驱动联调</span></footer>
    </main>
    {showReport && <dialog open className="connected-report"><button aria-label="关闭回测摘要" onClick={() => setShowReport(false)}>关闭</button><h2>真实历史回测摘要</h2><p>单位 km/h；误差越小越好。简单基线：未来速度保持当前值。样本来自各道路历史末段，不能代表未来保证。</p>
      {!report ? <p>正在读取…</p> : !report.metrics.length ? <p>尚未运行回测。</p> : <table><thead><tr><th>未来时距</th><th>点数</th><th>模型平均误差</th><th>基线平均误差</th></tr></thead><tbody>{report.metrics.map(m => <tr key={m.minutes}><td>{m.minutes} 分钟</td><td>{m.n}</td><td>{m.mae_kmh.toFixed(2)}</td><td>{m.baseline_mae_kmh.toFixed(2)}</td></tr>)}</tbody></table>}</dialog>}
  </div>;
}
