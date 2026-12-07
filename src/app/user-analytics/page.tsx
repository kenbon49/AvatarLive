'use client';

import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { SupportNav } from '@/components/support-nav';
import { API_BASE } from '@/lib/api';
import base from '@/app/support.module.css';
import styles from '@/app/business-analytics.module.css';

type Report = {
  periodDays: number;
  generatedAt: string;
  rooms: { id: string; name: string }[];
  summary: { identifiedUsers: number; returningUsers: number; engagedUsers: number; engagementRate: number; events: number; comments: number; anonymousEvents: number };
  trend: { key: string; users: number; events: number }[];
  eventTypes: { type: string; label: string; events: number; users: number }[];
  topUsers: { name: string; events: number; quantity: number; rooms: string[]; eventTypes: { label: string; events: number }[]; lastSeenAt: string }[];
};

const periods = [7, 30, 90, 365] as const;

function timestamp(value: string) {
  return new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

export default function UserAnalyticsPage() {
  const [days, setDays] = useState<number>(30);
  const [roomId, setRoomId] = useState('');
  useEffect(() => { setRoomId(new URLSearchParams(window.location.search).get('roomId') || ''); }, []);
  const [reload, setReload] = useState(0);
  const [report, setReport] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      setLoading(true); setError('');
      try {
        const params = new URLSearchParams({ days: String(days) });
        if (roomId) params.set('roomId', roomId);
        const response = await fetch(`${API_BASE}/api/v1/business-analytics/user-report?${params}`, { cache: 'no-store', signal: controller.signal });
        if (!response.ok) throw new Error(response.status === 401 ? '请先登录后查看用户分析' : '无法读取用户分析数据');
        setReport(await response.json() as Report);
      } catch (cause) {
        if (!controller.signal.aborted) { setReport(null); setError(cause instanceof Error ? cause.message : '无法读取用户分析数据'); }
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }
    void load();
    return () => controller.abort();
  }, [days, roomId, reload]);

  const peak = Math.max(1, ...(report?.trend.map((item) => item.users) ?? [0]));
  const summary = report?.summary;
  return <main className={`${base.page} ${styles.page}`}>
    <SupportNav title="用户分析" />
    <section className={styles.content}>
      <div className={styles.heading}><div><h2>互动用户概览</h2><p>基于已接收平台事件 · 北京时间</p></div><button className={styles.refresh} type="button" title="刷新报告" aria-label="刷新报告" disabled={loading} onClick={() => setReload((value) => value + 1)}><RefreshCw size={17} /></button></div>
      <div className={styles.filters}><div className={styles.periods} role="group" aria-label="统计周期">{periods.map((period) => <button key={period} type="button" aria-pressed={days === period} onClick={() => setDays(period)}>{period} 天</button>)}</div><label className={styles.roomFilter}><span>直播间</span><select value={roomId} onChange={(event) => setRoomId(event.target.value)}><option value="">全部直播间</option>{report?.rooms.map((room) => <option key={room.id} value={room.id}>{room.name}</option>)}</select></label></div>
      {loading && <p className={styles.feedback} role="status">正在读取用户分析…</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
      {report && !loading && <>
        <p className={styles.updated}>更新于 {timestamp(report.generatedAt)} · 统计从所选周期首日 00:00 起</p>
        <div className={styles.metrics}><div><strong>{summary?.identifiedUsers}</strong><span>识别到的互动用户</span></div><div><strong>{summary?.returningUsers}</strong><span>重复互动用户</span></div><div><strong>{summary?.engagedUsers}</strong><span>参与用户</span></div><div><strong>{summary?.engagementRate}%</strong><span>参与率</span></div><div><strong>{summary?.events}</strong><span>互动事件</span></div><div><strong>{summary?.comments}</strong><span>评论事件</span></div><div><strong>{summary?.anonymousEvents}</strong><span>未带用户标识事件</span></div><div><strong>{report.rooms.length}</strong><span>覆盖直播间</span></div></div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>互动用户趋势</h3><span>按周或月聚合</span></div><div className={styles.chart} role="img" aria-label={`近 ${days} 天共识别 ${summary?.identifiedUsers} 位互动用户`}>{report.trend.map((item, index) => <div className={styles.barColumn} key={item.key} title={`${item.key}：${item.users} 位用户，${item.events} 个事件`}><span className={styles.barValue}>{item.users || ''}</span><span className={styles.barTrack}><span style={{ height: `${item.users ? Math.max(5, item.users / peak * 100) : 0}%` }} /></span><small>{days === 30 && index % 5 !== 0 ? '' : item.key.slice(5)}</small></div>)}</div></section>
        <div className={styles.twoColumns}><section className={styles.section}><div className={styles.sectionHeading}><h3>行为类型</h3><span>事件数 · 用户数</span></div>{report.eventTypes.length ? report.eventTypes.map((item) => <div className={styles.dataRow} key={item.type}><span>{item.label}</span><strong>{item.events} · {item.users}</strong></div>) : <p className={styles.empty}>所选周期暂无带用户标识的事件。</p>}</section><section className={styles.section}><div className={styles.sectionHeading}><h3>用户分层</h3><span>按互动频次</span></div><div className={styles.callout}><strong>重复互动用户</strong>：同一用户在周期内产生 2 个及以上事件。<br /><strong>参与用户</strong>：产生过评论、关注、点赞、礼物、商品点击或订单事件的用户。</div></section></div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>高频互动用户</h3><span>最多 10 位</span></div>{report.topUsers.length ? <div className={styles.tableWrap}><table><thead><tr><th>用户</th><th>事件数</th><th>数量</th><th>主要行为</th><th>最近互动</th></tr></thead><tbody>{report.topUsers.map((item) => <tr key={`${item.name}-${item.lastSeenAt}`}><td>{item.name}</td><td>{item.events}</td><td>{item.quantity}</td><td>{item.eventTypes.slice(0, 2).map((event) => `${event.label} ${event.events}`).join('、') || '—'}</td><td>{timestamp(item.lastSeenAt)}</td></tr>)}</tbody></table></div> : <p className={styles.empty}>当前周期暂无可识别的互动用户。</p>}</section>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>数据范围</h3></div><div className={styles.coverage}><div><strong>统计来源</strong><span>抖音直播采集和平台回调事件；只有带 actorId 或 actorName 的事件才会计入用户数。</span></div><div><strong>识别边界</strong><span>不同平台可能使用不同用户标识，同一用户跨平台不一定能合并；匿名事件只计入事件总量。</span></div></div></section>
      </>}
    </section>
  </main>;
}
