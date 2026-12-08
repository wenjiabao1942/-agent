import { afterEach, describe, expect, it, vi } from 'vitest';
import { chatRequest, displayTime, request, RequestError, STEPS } from './connected';

afterEach(() => vi.unstubAllGlobals());
describe('connected frontend contracts', () => {
  it('exposes only current plus six supported steps', () => {
    expect(STEPS).toEqual([0, 5, 10, 15, 20, 25, 30]);
    expect(STEPS).not.toContain(60);
  });
  it('preserves empty data and nulls from the backend', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ replay_at: null, observation_count: 0 }) }));
    expect(await request('/api/bootstrap')).toEqual({ replay_at: null, observation_count: 0 });
  });
  it('passes cancellation to detail requests', async () => {
    const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ speed: null }) });
    vi.stubGlobal('fetch', fetch); const controller = new AbortController();
    await request('/api/roads/a', controller.signal);
    expect(fetch.mock.calls[0][1].signal).toBe(controller.signal);
  });
  it('keeps the machine-readable session-expired code', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, json: async () => ({ error: '会话已失效', code: 'SESSION_EXPIRED' }) }));
    await expect(chatRequest({ text: '追问' }, new AbortController().signal)).rejects.toMatchObject({ code: 'SESSION_EXPIRED' });
  });
  it('sends chat only to the local backend as JSON', async () => {
    const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ text: '结果' }) });
    vi.stubGlobal('fetch', fetch);
    await chatRequest({ text: '路况', mode: 'live' }, new AbortController().signal);
    expect(fetch.mock.calls[0][0]).toBe('/api/agent/chat');
    expect(fetch.mock.calls[0][1].headers).toEqual({ 'Content-Type': 'application/json' });
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ text: '路况', mode: 'live' });
    expect(fetch.mock.calls[0][1].headers).not.toHaveProperty('Authorization');
  });
  it('displays source timestamps in Shanghai time', () => {
    expect(displayTime(null)).toBe('暂无记录');
    expect(displayTime('2026-12-03T06:30:00Z')).toContain('14:30:00');
  });
  it('uses a typed request failure', () => {
    expect(new RequestError('失败', 'EXAMPLE')).toBeInstanceOf(Error);
  });
});
