'use client';

import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { SupportNav } from '@/components/support-nav';
import { API_BASE } from '@/lib/api';
import base from '@/app/support.module.css';
import styles from './report.module.css';

type Room = { id: string; name: string };
type Report = {
  periodDays: number;
  generatedAt: string;
  rooms: Room[];
  summary: {
    roomCount: number; startedRuns: number; activeRuns: number; completedRuns: number;
    completedDurationSeconds: number; targetStarts: number; previewSessions: number;
    previewDurationSeconds: number; receivedEvents: number;
  };
  trend: { key: string; runs: number }[];
  platforms: { label: string; starts: number }[];
  eventTypes: { type: string; events: number; quantity: number }[];
  eventSources: { platform: string; events: number }[];
  roomStats: { id: string; name: string; runs: number; durationSeconds: number; receivedEvents: number }[];
  recentRuns: { id: string; roomName: string; status: string; startedAt: string; durationSeconds: number | null; platforms: string[] }[];
};

const periods = [7, 30, 90, 365] as const;
const eventLabels: Record<string, string> = {
  comment: '评论', viewer_enter: '进入直播间', follow: '关注', like: '点赞',
  gift: '礼物', order: '订单事件', product_click: '商品点击', system: '系统事件',
};
const runLabels: Record<string, string> = {
  live: '运行中', stopped: '已结束', failed: '运行失败', stopping: '正在结束',
};

function duration(seconds: number) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours} 小时 ${minutes} 分` : `${minutes} 分`;
}

function timestamp(value: string) {
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

function sourceName(value: string) {
  return value === 'screen_ocr' ? '历史屏幕评论' : value;
}

export default function LiveAnalyticsPage() {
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
      setLoading(true);
      setError('');
      try {
        const params = new URLSearchParams({ days: String(days) });
        if (roomId) params.set('roomId', roomId);
        const response = await fetch(`${API_BASE}/api/v1/live-analytics/report?${params}`, {
          cache: 'no-store', signal: controller.signal,
        });
        if (!response.ok) throw new Error(response.status === 401 ? '请先登录后查看报告' : '无法读取直播分析数据');
        setReport(await response.json() as Report);
      } catch (cause) {
        if (!controller.signal.aborted) {
          setReport(null);
          setError(cause instanceof Error ? cause.message : '无法读取直播分析数据');
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [days, roomId, reload]);

  const summary = report?.summary;
  const peak = Math.max(1, ...(report?.trend.map((item) => item.runs) ?? [0]));

  return <main className={`${base.page} ${styles.page}`}>
    <SupportNav title="直播分析报告" />
    <section className={styles.content}>
      <div className={styles.heading}>
        <div><h2>直播运行概览</h2><p>当前账号记录 · 北京时间</p></div>
        <button className={styles.refresh} type="button" title="刷新报告" aria-label="刷新报告" disabled={loading} onClick={() => setReload((value) => value + 1)}><RefreshCw size={17} /></button>
      </div>
      <div className={styles.filters}>
        <div className={styles.periods} role="group" aria-label="统计周期">
          {periods.map((period) => <button key={period} type="button" aria-pressed={days === period} onClick={() => setDays(period)}>{period} 天</button>)}
        </div>
        <label className={styles.roomFilter}><span>直播间</span><select value={roomId} onChange={(event) => setRoomId(event.target.value)}><option value="">全部直播间</option>{report?.rooms.map((room) => <option key={room.id} value={room.id}>{room.name}</option>)}</select></label>
      </div>
      {loading && <p className={styles.feedback} role="status">正在读取报告…</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
      {report && !loading && <>
        <p className={styles.updated}>更新于 {timestamp(report.generatedAt)} · 统计从所选周期首日 00:00 起</p>
        <div className={styles.metrics}>
          <div><strong>{summary?.startedRuns}</strong><span>已启动场次 · 已结束 {summary?.completedRuns}</span></div>
          <div><strong>{summary?.activeRuns}</strong><span>周期内仍运行</span></div>
          <div><strong>{duration(summary?.completedDurationSeconds ?? 0)}</strong><span>已结束场次时长</span></div>
          <div><strong>{summary?.targetStarts}</strong><span>推流目标启动</span></div>
          <div><strong>{summary?.previewSessions}</strong><span>本地预览会话 · {duration(summary?.previewDurationSeconds ?? 0)}</span></div>
          <div><strong>{summary?.receivedEvents}</strong><span>已接收互动事件</span></div>
        </div>
        <section className={styles.section} aria-label="开播趋势">
          <div className={styles.sectionHeading}><h3>开播趋势</h3><span>按场次启动时间统计</span></div>
          <div className={styles.chart} role="img" aria-label={`近 ${days} 天共启动 ${summary?.startedRuns} 场`}>
            {report.trend.map((item, index) => <div className={styles.barColumn} key={item.key} title={`${item.key}：${item.runs} 场`}>
              <span className={styles.barValue}>{item.runs || ''}</span>
              <span className={styles.barTrack}><span style={{ height: `${item.runs ? Math.max(5, item.runs / peak * 100) : 0}%` }} /></span>
              <small>{days === 30 && index % 5 !== 0 ? '' : item.key.slice(5)}</small>
            </div>)}
          </div>
        </section>
        <div className={styles.twoColumns}>
          <section className={styles.section}><div className={styles.sectionHeading}><h3>推流平台</h3><span>目标进程启动次数</span></div>
            {report.platforms.length ? report.platforms.map((item) => <div className={styles.dataRow} key={item.label}><span>{item.label}</span><strong>{item.starts}</strong></div>) : <p className={styles.empty}>所选周期暂无推流目标启动记录。</p>}
          </section>
          <section className={styles.section}><div className={styles.sectionHeading}><h3>已接收事件</h3><span>按接收时间统计</span></div>
            {report.eventTypes.length ? report.eventTypes.map((item) => <div className={styles.dataRow} key={item.type}><span>{eventLabels[item.type] ?? item.type}</span><strong>{item.events}</strong></div>) : <p className={styles.empty}>所选周期暂无平台事件。</p>}
          </section>
        </div>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>事件来源</h3><span>只统计已进入本系统的事件</span></div>
          {report.eventSources.length ? <div className={styles.sources}>{report.eventSources.map((item) => <span key={item.platform}>{sourceName(item.platform)} <strong>{item.events}</strong></span>)}</div> : <p className={styles.empty}>暂无已接收的事件来源。</p>}
        </section>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>直播间对比</h3><span>{summary?.roomCount} 个直播间</span></div>
          {report.roomStats.length ? <div className={styles.tableWrap}><table><thead><tr><th>直播间</th><th>启动场次</th><th>已结束时长</th><th>接收事件</th></tr></thead><tbody>{report.roomStats.map((room) => <tr key={room.id}><td>{room.name}</td><td>{room.runs}</td><td>{duration(room.durationSeconds)}</td><td>{room.receivedEvents}</td></tr>)}</tbody></table></div> : <p className={styles.empty}>当前账号还没有直播间。</p>}
        </section>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>最近开播</h3><span>最多 10 条</span></div>
          {report.recentRuns.length ? <div className={styles.tableWrap}><table><thead><tr><th>直播间</th><th>开始时间</th><th>状态</th><th>已结束时长</th><th>推流平台</th></tr></thead><tbody>{report.recentRuns.map((run) => <tr key={run.id}><td>{run.roomName}</td><td>{timestamp(run.startedAt)}</td><td>{runLabels[run.status] ?? run.status}</td><td>{run.durationSeconds === null ? '—' : duration(run.durationSeconds)}</td><td>{run.platforms.join('、') || '—'}</td></tr>)}</tbody></table></div> : <p className={styles.empty}>所选周期暂无开播记录。</p>}
        </section>
        <section className={styles.section}><div className={styles.sectionHeading}><h3>数据范围</h3></div>
          <div className={styles.coverage}><div><strong>系统已记录</strong><span>直播间、场次状态与时间、推流目标启动、本地预览会话。预览仅代表本系统内观看，不是平台播放量。</span></div>
            <div><strong>按接入情况接收</strong><span>已绑定抖音直播间的互动事件和已配置签名回调的平台事件。事件记录不代表平台全量互动；订单事件不等于已付款订单或 GMV。</span></div>
            <div><strong>尚无数据来源</strong><span>平台粉丝、曝光、播放量、流量来源、竞品账号、真实成交额与退款。365 天筛选只覆盖系统已保存的历史；平台数据需获得授权或导入官方数据后才能统计。</span></div></div>
        </section>
      </>}
    </section>
  </main>;
}
