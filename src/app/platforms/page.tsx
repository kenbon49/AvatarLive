'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Check, Copy, ExternalLink, LoaderCircle, PlugZap, RefreshCw } from 'lucide-react';
import { ProductShell } from '@/components/product-shell';
import { listLiveRoomSummaries, type LiveRoomSummary } from '@/lib/live-room-api';
import {
  disconnectDouyinConnection, getDouyinTasks, listDouyinBindings, listDouyinConnections,
  refreshDouyinConnection, runDouyinTask, saveDouyinBinding, startDouyinOauth,
  type DouyinBindingInput, type DouyinConnection, type DouyinLiveBinding, type DouyinMessageType,
} from '@/lib/douyin-api';
import styles from './platforms.module.css';

const messageTypes: { value: DouyinMessageType; label: string }[] = [
  { value: 'live_comment', label: '评论' },
  { value: 'live_like', label: '点赞' },
  { value: 'live_gift', label: '礼物' },
  { value: 'live_fansclub', label: '粉丝团' },
];

const emptyForm: DouyinBindingInput = { liveRoomId: '', roomid: '', appid: '', accessToken: '', callbackSecret: '' };

async function allLiveRooms(): Promise<LiveRoomSummary[]> {
  const rooms: LiveRoomSummary[] = [];
  while (true) {
    const page = await listLiveRoomSummaries(100, rooms.length);
    rooms.push(...page);
    if (page.length < 100) return rooms;
  }
}

function dateTime(value: string | null): string {
  if (!value) return '未知';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '未知' : date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

function taskLabel(value: string | undefined): string {
  return value === 'started' || value === 'running' ? '运行中' : value === 'stopped' ? '已停止' : value === 'error' ? '出错' : '待查询';
}

export default function PlatformsPage() {
  const [connections, setConnections] = useState<DouyinConnection[]>([]);
  const [bindings, setBindings] = useState<DouyinLiveBinding[]>([]);
  const [rooms, setRooms] = useState<LiveRoomSummary[]>([]);
  const [form, setForm] = useState<DouyinBindingInput>(emptyForm);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [oauthFeedback, setOauthFeedback] = useState('');
  const [notice, setNotice] = useState('');
  const [copied, setCopied] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [accounts, liveBindings, liveRooms] = await Promise.all([
        listDouyinConnections(), listDouyinBindings(), allLiveRooms(),
      ]);
      setConnections(accounts);
      setBindings(liveBindings);
      setRooms(liveRooms);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取平台连接失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get('douyin') === 'connected') {
      setNotice('抖音账号授权已完成。直播评论等事件还需配置直播玩法绑定。');
      window.history.replaceState(null, '', '/platforms');
    } else if (params.get('douyin') === 'error') {
      const messages: Record<string, string> = {
        denied: '抖音授权已取消或被拒绝。', missing_code: '抖音授权回调缺少必要信息，请重试。',
        expired: '授权状态已过期，请重新发起授权。', exchange_failed: '抖音令牌交换失败，请核对应用配置后重试。',
        invalid_token: '抖音未返回有效账号令牌，请重试。', encryption_key: '服务端缺少凭据加密密钥。',
      };
      setOauthFeedback(messages[params.get('reason') || ''] || '抖音授权失败，请重试。');
      window.history.replaceState(null, '', '/platforms');
    }
    void load();
  }, [load]);

  async function authorize() {
    setBusy('oauth'); setError(''); setNotice('');
    try {
      const result = await startDouyinOauth();
      window.location.assign(result.authorizationUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法开始抖音授权');
      setBusy('');
    }
  }

  async function accountAction(connection: DouyinConnection, action: 'refresh' | 'disconnect') {
    setBusy(`account:${connection.id}`); setError(''); setNotice('');
    try {
      if (action === 'refresh') {
        const updated = await refreshDouyinConnection(connection.id);
        setConnections((items) => items.map((item) => item.id === updated.id ? updated : item));
        setNotice('账号令牌已刷新。');
      } else {
        await disconnectDouyinConnection(connection.id);
        setConnections((items) => items.map((item) => item.id === connection.id ? { ...item, status: 'revoked' } : item));
        setNotice('已解除本地账号关联。');
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '账号操作失败');
    } finally {
      setBusy('');
    }
  }

  async function saveBinding(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy('binding'); setError(''); setNotice('');
    try {
      const saved = await saveDouyinBinding({
        liveRoomId: form.liveRoomId,
        roomid: form.roomid.trim(),
        appid: form.appid.trim(),
        accessToken: form.accessToken.trim(),
        callbackSecret: form.callbackSecret.trim(),
      });
      setBindings((items) => [saved, ...items.filter((item) => item.id !== saved.id)]);
      setForm(emptyForm);
      setNotice('直播玩法绑定已保存。请将回调地址配置到抖音玩法服务端，再启动所需数据任务。');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存直播玩法绑定失败');
    } finally {
      setBusy('');
    }
  }

  async function taskAction(binding: DouyinLiveBinding, action: 'start' | 'stop' | 'get', messageType?: DouyinMessageType) {
    setBusy(`task:${binding.id}:${messageType || 'all'}`); setError(''); setNotice('');
    try {
      const result = action === 'get' ? await getDouyinTasks(binding.id) : await runDouyinTask(binding.id, action, messageType!);
      setBindings((items) => items.map((item) => item.id === binding.id ? result.binding : item));
      const failed = Object.entries(result.results).filter(([, item]) => !item?.ok);
      if (failed.length) setError(failed.map(([type, item]) => `${messageTypes.find((entry) => entry.value === type)?.label || type}：${item?.error || '操作失败'}`).join('；'));
      else setNotice(action === 'get' ? '任务接口检查完成；显示状态按本系统最近一次启动或停止操作记录。' : action === 'start' ? '数据任务已启动。' : '数据任务已停止。');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '直播数据任务操作失败');
    } finally {
      setBusy('');
    }
  }

  async function copyCallback(binding: DouyinLiveBinding) {
    try {
      await navigator.clipboard.writeText(binding.callbackUrl);
      setCopied(binding.id);
      window.setTimeout(() => setCopied(''), 2000);
    } catch {
      setError('复制失败，请手动选择回调地址。');
    }
  }

  return <ProductShell><main className={`consoleMain ${styles.page}`}>
    <header className={styles.heading}><div><span className={styles.kicker}>平台连接</span><h1>抖音账号与直播玩法</h1><p>连接抖音开放平台账号，配置直播玩法回调，并管理互动数据任务。</p></div><button className={styles.secondary} type="button" onClick={() => void load()} disabled={loading || Boolean(busy)}><RefreshCw size={16} />刷新</button></header>
    {loading && <p className={styles.feedback} role="status"><LoaderCircle size={16} />正在读取连接信息…</p>}
    {error && <p className={styles.error} role="alert">{error}</p>}
    {oauthFeedback && <p className={styles.error} role="alert">{oauthFeedback}</p>}
    {notice && <p className={styles.notice} role="status">{notice}</p>}

    <section className={styles.panel}><div className={styles.sectionHead}><div><h2>1. 抖音账号授权</h2><p>用于抖音账号级开放 API。服务端需先配置 client key、client secret、HTTPS 授权回调地址和凭据加密密钥。</p></div><button className={styles.primary} type="button" onClick={() => void authorize()} disabled={Boolean(busy)}><ExternalLink size={16} />{busy === 'oauth' ? '正在跳转…' : '授权抖音账号'}</button></div>
      <div className={styles.list}>{connections.length ? connections.map((connection) => <article className={styles.item} key={connection.id}><div className={styles.itemTop}><div><strong>抖音账号 {connection.openId}</strong><span>权限：{connection.scopes.join('、') || '未返回'} · access token 到期：{dateTime(connection.accessTokenExpiresAt)}</span></div><em className={connection.status === 'active' ? styles.running : styles.stopped}>{connection.status === 'active' ? '已连接' : connection.status === 'revoked' ? '已解绑' : '异常'}</em></div>{connection.lastError && <p className={styles.inlineError}>{connection.lastError}</p>}<div className={styles.actions}><button type="button" disabled={Boolean(busy) || connection.status === 'revoked'} onClick={() => void accountAction(connection, 'refresh')}>刷新令牌</button><button type="button" disabled={Boolean(busy) || connection.status === 'revoked'} onClick={() => void accountAction(connection, 'disconnect')}>解除本地关联</button></div></article>) : !loading && <p className={styles.empty}>尚未授权抖音账号。</p>}</div>
    </section>

    <section className={styles.panel}><div className={styles.sectionHead}><div><h2>2. 绑定直播玩法</h2><p>评论、点赞、礼物和粉丝团数据需要已审核的抖音直播小玩法，并在抖音直播间挂载。普通 OAuth 授权不能直接提供这些事件。</p></div></div>
      <form className={styles.form} onSubmit={(event) => void saveBinding(event)}>
        <label><span>本系统直播间</span><select required value={form.liveRoomId} onChange={(event) => setForm({ ...form, liveRoomId: event.target.value })}><option value="">选择直播间</option>{rooms.map((room) => <option key={room.id} value={room.id}>{room.name}</option>)}</select></label>
        <label><span>抖音直播 roomid</span><input required maxLength={120} value={form.roomid} onChange={(event) => setForm({ ...form, roomid: event.target.value })} placeholder="抖音直播间 roomid" /></label>
        <label><span>玩法 appid</span><input required maxLength={200} value={form.appid} onChange={(event) => setForm({ ...form, appid: event.target.value })} placeholder="已审核的直播玩法 appid" /></label>
        <label><span>玩法 access token</span><input required type="password" autoComplete="new-password" maxLength={2000} value={form.accessToken} onChange={(event) => setForm({ ...form, accessToken: event.target.value })} placeholder="直播玩法凭据" /></label>
        <label><span>回调 secret</span><input required type="password" autoComplete="new-password" minLength={8} maxLength={1000} value={form.callbackSecret} onChange={(event) => setForm({ ...form, callbackSecret: event.target.value })} placeholder="至少 8 个字符" /></label>
        <div className={styles.formFooter}><span>同一系统直播间再次保存会更新绑定，并重置任务状态。凭据仅在提交时发送，页面不回显。</span><button className={styles.primary} type="submit" disabled={Boolean(busy) || !rooms.length}><PlugZap size={16} />{busy === 'binding' ? '保存中…' : '保存直播玩法绑定'}</button></div>
      </form>
      {!rooms.length && !loading && <p className={styles.empty}>还没有直播间。请先<Link href="/live/rooms">创建直播间</Link>。</p>}
    </section>

    <section className={styles.panel}><div className={styles.sectionHead}><div><h2>3. 回调与数据任务</h2><p>将每个绑定的回调地址填入抖音玩法服务端，再启动需要的事件任务。</p></div></div>
      <div className={styles.list}>{bindings.length ? bindings.map((binding) => <article className={styles.item} key={binding.id}><div className={styles.itemTop}><div><strong>{rooms.find((room) => room.id === binding.liveRoomId)?.name || binding.liveRoomId}</strong><span>抖音 roomid：{binding.roomid} · appid：{binding.appid}</span></div><button className={styles.secondary} type="button" disabled={Boolean(busy)} onClick={() => void taskAction(binding, 'get')}><RefreshCw size={14} />检查任务接口</button></div><div className={styles.callback}><span>玩法回调地址</span><code>{binding.callbackUrl}</code><button type="button" onClick={() => void copyCallback(binding)}>{copied === binding.id ? <Check size={14} /> : <Copy size={14} />}{copied === binding.id ? '已复制' : '复制'}</button></div><div className={styles.taskList}>{messageTypes.map((type) => { const state = binding.taskStatus[type.value]; const active = state === 'started' || state === 'running'; return <div className={styles.task} key={type.value}><span>{type.label}</span><em className={active ? styles.running : state === 'error' ? styles.failed : styles.stopped}>{taskLabel(state)}</em><button type="button" disabled={Boolean(busy) || active} onClick={() => void taskAction(binding, 'start', type.value)}>启动</button><button type="button" disabled={Boolean(busy) || !active} onClick={() => void taskAction(binding, 'stop', type.value)}>停止</button></div>; })}</div>{binding.lastError && <p className={styles.inlineError}>{binding.lastError}</p>}</article>) : !loading && <p className={styles.empty}>尚未绑定直播玩法。</p>}</div>
    </section>
    <p className={styles.footnote}>抖音回调入库后，可在<Link href="/user-analytics">用户分析</Link>和<Link href="/market-insights">市场洞察</Link>查看统计。RTMP 推流目标仍在直播间的开播编排中设置。</p>
  </main></ProductShell>;
}
