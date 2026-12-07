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
  summary: { events: number; uniqueUsers: number; comments: number; follows: number; likes: number; gifts: number; productClicks: number; orders: number; observedConversionRate: number };
  trend: { key: string; events: number; orders: number; productClicks: number; comments: number }[];
  platforms: { platform: string; events: number; users: number }[];
  eventTypes: { type: string; label: string; events: number }[];
  products: { name: string; events: number; clicks: number; orders: number; quantity: number; users: number }[];
  topics: { term: string; mentions: number }[];
  comments: { text: string; mentions: number; users: number }[];
  recommendations: string[];
  dataScope: string[];
};

const periods = [7, 30, 90, 365] as const;

function timestamp(value: string) {
  return new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

export default function MarketInsightsPage() {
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
        const response = await fetch(`${API_BASE}/api/v1/business-analytics/market-report?${params}`, { cache: 'no-store', signal: controller.signal });
        if (!response.ok) throw new Error(response.status === 401 ? '请先登录后查看市场洞察' : '无法读取市场洞察数据');
        setReport(await response.json() as Report);
      } catch (cause) {
        if (!controller.signal.aborted) { setReport(null); setError(cause instanceof Error ? cause.message : '无法读取市场洞察数据'); }
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }
    void load();
    return () => controller.abort();
  }, [days, roomId, reload]);
  const peak = Math.max(1, ...(report?.trend.map((item) => item.events) ?? [0]));
  const summary = report?.summary;
  return <main className={`${base.page} ${styles.page}`}>
    <SupportNav title="市场洞察" />
    <section className={styles.content}>
      <div className={styles.heading}><div><h2>商品与渠道洞察</h2><p>从互动、商品点击、订单和评论中提取可执行信号 · 北京时间</p></div><button className={styles.refresh} type="button" title="刷新报告" aria-label="刷新报告" disabled={loading} onClick={() => setReload((value) => value + 1)}><RefreshCw size={17} /></button></div>
      <div className={styles.filters}><div className={styles.periods} role="group" aria-label="统计周期">{periods.map((period) => <button key={period} type="button" aria-pressed={days === period} onClick={() => setDays(period)}>{period} 天</button>)}</div><label className={styles.roomFilter}><span>直播间</span><select value={roomId} onChange={(event) => setRoomId(event.target.value)}><option value="">全部直播间</option>{report?.rooms.map((room) => <option key={room.id} value={room.id}>{room.name}</option>)}</select></label></div>
      {loading && <p className={styles.feedback} role="status">正在读取市场洞察…</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
      {report && !loading && <>
        <p className={styles.updated}>更新于 {timestamp(report.generatedAt)} · 统计从所选周期首日 00:00 起</p>
        <div className={styles.metrics}><div><strong>{summary?.events}</strong><span>互动事件</span></div><div><strong>{summary?.uniqueUsers}</strong><span>互动用户</span></div><div><strong>{summary?.productClicks}</strong><span>商品点击</span></div><div><strong>{summary?.orders}</strong><span>订单事件</span></div><div><strong>{summary?.observedConversionRate}%</strong><span>观测转化率</span></div><div><strong>{summary?.follows}</strong><span>新增关注事件</span></div><div><strong>{summary?.likes}</strong><span>点赞事件</span></div><div><strong>{summary?.gifts}</strong><span>礼物事件</span></div></div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>市场信号趋势</h3><span>事件总量 · 商品点击 · 订单</span></div><div className={styles.chart} role="img" aria-label={`近 ${days} 天共 ${summary?.events} 个市场事件`}>{report.trend.map((item, index) => <div className={styles.barColumn} key={item.key} title={`${item.key}：${item.events} 个事件`}><span className={styles.barValue}>{item.events || ''}</span><span className={styles.barTrack}><span style={{ height: `${item.events ? Math.max(5, item.events / peak * 100) : 0}%` }} /></span><small>{days === 30 && index % 5 !== 0 ? '' : item.key.slice(5)}</small></div>)}</div></section>
        <div className={styles.twoColumns}><section className={styles.section}><div className={styles.sectionHeading}><h3>渠道表现</h3><span>事件数 · 用户数</span></div>{report.platforms.length ? report.platforms.map((item) => <div className={styles.dataRow} key={item.platform}><span>{item.platform}</span><strong>{item.events} · {item.users}</strong></div>) : <p className={styles.empty}>暂无平台事件。</p>}</section><section className={styles.section}><div className={styles.sectionHeading}><h3>事件结构</h3><span>按事件数量</span></div>{report.eventTypes.length ? report.eventTypes.slice(0, 8).map((item) => <div className={styles.dataRow} key={item.type}><span>{item.label}</span><strong>{item.events}</strong></div>) : <p className={styles.empty}>暂无市场事件。</p>}</section></div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>商品表现</h3><span>最多 10 个已标识商品</span></div>{report.products.length ? <div className={styles.tableWrap}><table><thead><tr><th>商品</th><th>点击</th><th>订单</th><th>数量</th><th>互动用户</th></tr></thead><tbody>{report.products.map((item) => <tr key={item.name}><td>{item.name}</td><td>{item.clicks}</td><td>{item.orders}</td><td>{item.quantity}</td><td>{item.users}</td></tr>)}</tbody></table></div> : <p className={styles.empty}>暂无带商品标识的点击或订单事件。</p>}</section>
        <div className={styles.twoColumns}><section className={styles.section}><div className={styles.sectionHeading}><h3>评论话题</h3><span>本地词频</span></div>{report.topics.length ? <div className={styles.tagList}>{report.topics.map((item) => <span key={item.term}>{item.term}<strong>{item.mentions}</strong></span>)}</div> : <p className={styles.empty}>暂无可提取的评论话题。</p>}</section><section className={styles.section}><div className={styles.sectionHeading}><h3>高频评论</h3><span>最多 8 条</span></div>{report.comments.length ? report.comments.map((item) => <div className={styles.dataRow} key={item.text}><span>{item.text}</span><strong>{item.mentions}</strong></div>) : <p className={styles.empty}>暂无评论内容。</p>}</section></div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>运营建议</h3></div>{report.recommendations.map((item) => <div className={styles.callout} key={item}>{item}</div>)}</section>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>数据范围</h3></div><div className={styles.coverage}>{report.dataScope.map((item, index) => <div key={item}><strong>{index === 0 ? '统计来源' : index === 1 ? '转化口径' : '话题口径'}</strong><span>{item}</span></div>)}</div></section>
      </>}
    </section>
  </main>;
}
