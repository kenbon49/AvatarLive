'use client';

import { useEffect, useId, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import Link from 'next/link';
import { CircleStop, Link2, LoaderCircle, Pencil, Radio, RefreshCw, X } from 'lucide-react';
import { API_BASE } from '@/lib/api';
import type { LiveRoomDataSource } from '@/lib/live-room-api';
import styles from './douyin-data-dashboard.module.css';

type Period = 7 | 30 | 90 | 365;
type Tab = 'live' | 'users' | 'market';
type LiveReport = {
  generatedAt: string;
  summary: { startedRuns: number; activeRuns: number; receivedEvents: number; targetStarts: number };
  eventTypes: { type: string; events: number; quantity: number }[];
  eventSources: { platform: string; events: number }[];
};
type UserReport = {
  generatedAt: string;
  summary: { identifiedUsers: number; returningUsers: number; engagedUsers: number; engagementRate: number; comments: number; anonymousEvents: number };
  trend: { key: string; users: number; events: number }[];
  eventTypes: { type: string; label: string; events: number; users: number }[];
  topUsers: { name: string; events: number; eventTypes: { label: string; events: number }[]; lastSeenAt: string }[];
};
type MarketReport = {
  generatedAt: string;
  summary: { events: number; uniqueUsers: number; comments: number; follows: number; likes: number; gifts: number; productClicks: number; orders: number };
  trend: { key: string; events: number; comments: number; productClicks: number; orders: number }[];
  topics: { term: string; mentions: number }[];
  comments: { text: string; mentions: number; users: number }[];
  products: { name: string; clicks: number; orders: number; users: number }[];
  recommendations: string[];
};
type Reports = { live: LiveReport; users: UserReport; market: MarketReport };

const EVENT_LABELS: Record<string, string> = {
  comment: '评论', viewer_enter: '进入直播间', follow: '关注', like: '点赞',
  gift: '礼物', product_click: '商品点击', order: '订单事件', system: '系统事件',
};
const STATUS_LABELS: Record<string, string> = {
  connecting: '采集中', collecting: '采集中', reconnecting: '重连中',
  ended: '直播已结束', waiting: '等待开播', error: '连接异常', stopped: '已停止', unconfigured: '待配置',
};
const TABS: { id: Tab; label: string; href: string }[] = [
  { id: 'live', label: '直播分析', href: '/live-analytics' },
  { id: 'users', label: '用户分析', href: '/user-analytics' },
  { id: 'market', label: '市场洞察', href: '/market-insights' },
];
const CHART_COLORS = ['#6965df', '#24aa9e', '#f2a45f', '#e67987', '#79a2eb', '#a785d6'];

function dateTime(value?: string | null) {
  if (!value) return '暂无';
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return <div className={styles.metric}><strong>{value}</strong><span>{label}</span></div>;
}

function Section({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return <section className={styles.section}><div className={styles.sectionHeading}><h3>{title}</h3>{note && <span>{note}</span>}</div>{children}</section>;
}

function Empty({ children }: { children: ReactNode }) {
  return <p className={styles.empty}>{children}</p>;
}

type ChartSeries = { label: string; values: number[]; color: string };
type ChartHover = { index: number; left: number; top: number };

function ringFraction(event: ReactPointerEvent<HTMLDivElement>): number | null {
  const ring = event.currentTarget.getBoundingClientRect();
  const inner = event.currentTarget.firstElementChild?.getBoundingClientRect();
  const dx = event.clientX - ring.left - ring.width / 2;
  const dy = event.clientY - ring.top - ring.height / 2;
  const radius = Math.hypot(dx, dy);
  if (radius > Math.min(ring.width, ring.height) / 2 || radius < (inner ? Math.min(inner.width, inner.height) / 2 : 0)) return null;
  return ((Math.atan2(dx, -dy) + Math.PI * 2) % (Math.PI * 2)) / (Math.PI * 2);
}

function hoverPosition(event: ReactPointerEvent<HTMLDivElement>, layout: HTMLDivElement): Pick<ChartHover, 'left' | 'top'> {
  const rect = layout.getBoundingClientRect();
  const x = event.clientX - rect.left;
  const y = event.clientY - rect.top;
  return {
    left: Math.max(8, x + 188 > rect.width ? x - 188 : x + 14),
    top: Math.max(6, Math.min(y - 48, rect.height - 85)),
  };
}

function TrendChart({ title, note, labels, series }: { title: string; note: string; labels: string[]; series: ChartSeries[] }) {
  const gradientId = useId().replace(/:/g, '');
  const [hovered, setHovered] = useState<ChartHover | null>(null);
  const width = 760;
  const height = 220;
  const left = 38;
  const right = 13;
  const top = 18;
  const bottom = 31;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const maximum = Math.max(1, ...series.flatMap((item) => item.values));
  const hasData = series.some((item) => item.values.some((value) => value > 0));
  const pointX = (index: number) => left + (labels.length === 1 ? plotWidth / 2 : index / Math.max(1, labels.length - 1) * plotWidth);
  const pointY = (value: number) => top + (1 - value / maximum) * plotHeight;
  const paths = series.map((item) => item.values.map((value, index) => `${index ? 'L' : 'M'} ${pointX(index).toFixed(1)} ${pointY(value).toFixed(1)}`).join(' '));
  const area = series[0]?.values.length ? `${paths[0]} L ${pointX(labels.length - 1).toFixed(1)} ${top + plotHeight} L ${pointX(0).toFixed(1)} ${top + plotHeight} Z` : '';
  const ticks = [0, Math.round((labels.length - 1) / 3), Math.round((labels.length - 1) * 2 / 3), labels.length - 1];
  const shortDate = (key: string) => key.length === 7 ? key : key.slice(5);
  const showTooltip = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (!labels.length) return;
    const svgRect = event.currentTarget.getBoundingClientRect();
    const shellRect = event.currentTarget.parentElement?.parentElement?.getBoundingClientRect();
    if (!shellRect || !svgRect.width) return;
    const chartX = (event.clientX - svgRect.left) / svgRect.width * width;
    const index = Math.max(0, Math.min(labels.length - 1, Math.round((chartX - left) / plotWidth * (labels.length - 1))));
    const pointerX = event.clientX - shellRect.left;
    const pointerY = event.clientY - shellRect.top;
    const tooltipLeft = pointerX + 188 > shellRect.width ? Math.max(8, pointerX - 188) : pointerX + 14;
    const tooltipTop = Math.max(6, Math.min(pointerY - 48, shellRect.height - 112));
    setHovered({ index, left: tooltipLeft, top: tooltipTop });
  };
  return <section className={`${styles.section} ${styles.trendCard}`}>
    <div className={styles.sectionHeading}><div><h3>{title}</h3><span>{note}</span></div><span>悬停查看各日期数据</span></div>
    <div className={styles.chartLegend}>{series.map((item) => <span key={item.label}><i style={{ background: item.color }} />{item.label}</span>)}</div>
    <div className={styles.chartShell}>
      <div className={styles.chartWrap}>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${title}：${series.map((item) => `${item.label}合计 ${item.values.reduce((sum, value) => sum + value, 0)}`).join('，')}`} preserveAspectRatio="none" onPointerEnter={showTooltip} onPointerMove={showTooltip} onPointerLeave={() => setHovered(null)}>
        <defs><linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={series[0]?.color || CHART_COLORS[0]} stopOpacity=".2" /><stop offset="100%" stopColor={series[0]?.color || CHART_COLORS[0]} stopOpacity="0" /></linearGradient></defs>
        <rect x="0" y="0" width={width} height={height} fill="transparent" pointerEvents="all" />
        {[0, .5, 1].map((fraction) => <g key={fraction}><line x1={left} x2={width - right} y1={top + fraction * plotHeight} y2={top + fraction * plotHeight} className={styles.gridLine} /><text x={left - 8} y={top + fraction * plotHeight + 4} textAnchor="end" className={styles.axisText}>{Math.round(maximum * (1 - fraction))}</text></g>)}
        {hasData && <><path d={area} fill={`url(#${gradientId})`} />{paths.map((path, index) => <path key={series[index].label} d={path} fill="none" stroke={series[index].color} strokeWidth={index ? 2.5 : 3.5} strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />)}</>}
        {hovered !== null && <><line x1={pointX(hovered.index)} x2={pointX(hovered.index)} y1={top} y2={top + plotHeight} className={styles.crosshair} />{hasData && series.map((item) => <circle key={item.label} cx={pointX(hovered.index)} cy={pointY(item.values[hovered.index] ?? 0)} r="5" fill={item.color} stroke="white" strokeWidth="2" vectorEffect="non-scaling-stroke" />)}</>}
        {ticks.filter((index, position) => ticks.indexOf(index) === position && labels[index]).map((index) => <text key={index} x={pointX(index)} y={height - 5} textAnchor={index === 0 ? 'start' : index === labels.length - 1 ? 'end' : 'middle'} className={styles.axisText}>{shortDate(labels[index])}</text>)}
      </svg>
      {!hasData && <div className={styles.chartEmpty}>所选周期暂无趋势数据，采集到事件后会自动绘制</div>}
      </div>
      {hovered && <div className={styles.chartTooltip} role="tooltip" style={{ left: hovered.left, top: hovered.top }}><strong>{labels[hovered.index]}</strong>{series.map((item) => <div key={item.label}><i style={{ background: item.color }} /><span>{item.label}</span><b>{item.values[hovered.index] ?? 0}</b></div>)}</div>}
    </div>
  </section>;
}

function DonutChart({ items, centerLabel }: { items: { label: string; value: number }[]; centerLabel: string }) {
  const layoutRef = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState<ChartHover | null>(null);
  const positive = items.filter((item) => item.value > 0);
  const visible = positive.length > 6
    ? [...positive.slice(0, 5), { label: '其他', value: positive.slice(5).reduce((sum, item) => sum + item.value, 0) }]
    : positive;
  const total = items.reduce((sum, item) => sum + item.value, 0);
  let angle = 0;
  const stops = visible.map((item, index) => {
    const start = angle;
    angle += item.value / total * 100;
    return `${CHART_COLORS[index % CHART_COLORS.length]} ${start}% ${angle}%`;
  });
  if (angle < 100) stops.push(`#e7eaf2 ${angle}% 100%`);
  const showItem = (event: ReactPointerEvent<HTMLDivElement>, index: number) => {
    if (layoutRef.current && visible[index]) setHovered({ index, ...hoverPosition(event, layoutRef.current) });
  };
  const showSlice = (event: ReactPointerEvent<HTMLDivElement>) => {
    const fraction = total ? ringFraction(event) : null;
    if (fraction === null) { setHovered(null); return; }
    let share = 0;
    const index = visible.findIndex((item) => (share += item.value / total) > fraction);
    showItem(event, index < 0 ? visible.length - 1 : index);
  };
  const active = hovered && visible[hovered.index];
  return <div className={styles.donutLayout} ref={layoutRef}>
    <div className={styles.donut} style={{ background: total ? `conic-gradient(${stops.join(', ')})` : '#e7eaf2' }} role="img" aria-label={`${centerLabel} ${total}，${visible.map((item) => `${item.label} ${item.value}`).join('，')}`} onPointerEnter={showSlice} onPointerMove={showSlice} onPointerLeave={() => setHovered(null)}><div><strong>{total}</strong><span>{centerLabel}</span></div></div>
    <div className={styles.donutLegend}>{visible.length ? visible.map((item, index) => <div key={item.label} className={hovered?.index === index ? styles.donutLegendActive : undefined} onPointerEnter={(event) => showItem(event, index)} onPointerMove={(event) => showItem(event, index)} onPointerLeave={() => setHovered(null)}><i style={{ background: CHART_COLORS[index % CHART_COLORS.length] }} /><span>{item.label}</span><strong>{item.value}</strong><small>{Math.round(item.value / total * 100)}%</small></div>) : <Empty>等待直播间互动事件…</Empty>}</div>
    {active && <div className={styles.chartTooltip} role="tooltip" style={{ left: hovered.left, top: hovered.top }}><strong>{centerLabel} · {active.label}</strong><div><i style={{ background: CHART_COLORS[hovered.index % CHART_COLORS.length] }} /><span>事件数</span><b>{active.value}</b></div><div><span>占比</span><b>{(active.value / total * 100).toFixed(1)}%</b></div></div>}
  </div>;
}

function RankBars({ items, empty }: { items: { label: string; value: number; detail?: string }[]; empty: string }) {
  const visible = items.filter((item) => item.value > 0).slice(0, 7);
  const maximum = Math.max(1, ...visible.map((item) => item.value));
  return visible.length ? <div className={styles.rankList}>{visible.map((item, index) => <div className={styles.rankItem} key={`${item.label}-${index}`}><div><span title={item.label}>{item.label}</span><strong>{item.value}{item.detail && <small> · {item.detail}</small>}</strong></div><span className={styles.rankTrack}><span style={{ width: `${Math.max(4, item.value / maximum * 100)}%`, background: CHART_COLORS[index % CHART_COLORS.length] }} /></span></div>)}</div> : <Empty>{empty}</Empty>;
}

function PercentRing({ value, total }: { value: number; total: number }) {
  const layoutRef = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState<ChartHover | null>(null);
  const percent = total ? Math.min(100, Math.max(0, value / total * 100)) : 0;
  const showSlice = (event: ReactPointerEvent<HTMLDivElement>) => {
    const fraction = total ? ringFraction(event) : null;
    if (fraction === null || !layoutRef.current) { setHovered(null); return; }
    setHovered({ index: fraction < percent / 100 ? 0 : 1, ...hoverPosition(event, layoutRef.current) });
  };
  const engaged = Math.min(total, Math.max(0, value));
  const activeValue = hovered?.index === 0 ? engaged : total - engaged;
  return <div className={styles.percentLayout} ref={layoutRef}><div className={styles.percentRing} style={{ background: `conic-gradient(#24aa9e 0% ${percent}%, #e7eaf2 ${percent}% 100%)` }} role="img" aria-label={`参与用户 ${value} 人，占识别用户 ${percent.toFixed(1)}%`} onPointerEnter={showSlice} onPointerMove={showSlice} onPointerLeave={() => setHovered(null)}><div><strong>{percent.toFixed(1)}%</strong><span>参与率</span></div></div><p>识别用户 <strong>{total}</strong> 位，其中 <strong>{value}</strong> 位产生过进场以外的互动。重复互动用户是周期内出现两次以上的用户。</p>{hovered && <div className={styles.chartTooltip} role="tooltip" style={{ left: hovered.left, top: hovered.top }}><strong>{hovered.index === 0 ? '参与用户' : '未参与用户'}</strong><div><i style={{ background: hovered.index === 0 ? '#24aa9e' : '#e7eaf2' }} /><span>人数</span><b>{activeValue}</b></div><div><span>占比</span><b>{total ? (activeValue / total * 100).toFixed(1) : '0.0'}%</b></div></div>}</div>;
}

async function readReport<T>(path: string, roomId: string, days: Period, signal: AbortSignal): Promise<T> {
  const params = new URLSearchParams({ roomId, days: String(days) });
  const response = await fetch(`${API_BASE}${path}?${params}`, { cache: 'no-store', signal });
  if (!response.ok) throw new Error(response.status === 401 ? '登录已失效，请重新登录' : `读取数据失败（${response.status}）`);
  return response.json() as Promise<T>;
}

export function DouyinDataDashboard({ roomId, roomName, source, enabled, onClose, onEdit, onStop }: {
  roomId: string;
  roomName: string;
  source: LiveRoomDataSource | null;
  enabled: boolean;
  onClose: () => void;
  onEdit: () => void;
  onStop: () => Promise<void>;
}) {
  const [tab, setTab] = useState<Tab>('live');
  const [days, setDays] = useState<Period>(7);
  const [reload, setReload] = useState(0);
  const [reports, setReports] = useState<Reports | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState('');

  useEffect(() => { setReports(null); setError(''); }, [roomId, days]);

  useEffect(() => {
    let active = true;
    let busy = false;
    let request: AbortController | null = null;
    const refresh = async () => {
      if (busy) return;
      busy = true;
      request = new AbortController();
      setRefreshing(true);
      try {
        const signal = request.signal;
        const [live, users, market] = await Promise.all([
          readReport<LiveReport>('/api/v1/live-analytics/report', roomId, days, signal),
          readReport<UserReport>('/api/v1/business-analytics/user-report', roomId, days, signal),
          readReport<MarketReport>('/api/v1/business-analytics/market-report', roomId, days, signal),
        ]);
        if (active) { setReports({ live, users, market }); setError(''); }
      } catch (cause) {
        if (active) setError(cause instanceof Error ? cause.message : '读取数据失败');
      } finally {
        busy = false;
        if (active) setRefreshing(false);
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 10000);
    return () => { active = false; window.clearInterval(timer); request?.abort(); };
  }, [roomId, days, reload]);

  const currentTab = TABS.find((item) => item.id === tab)!;
  const generatedAt = reports?.[tab].generatedAt;
  const collecting = enabled && (source?.status === 'connecting' || source?.status === 'collecting');
  const statusLabel = stopping ? '正在停止' : !enabled ? '已停止' : source ? STATUS_LABELS[source.status] || source.status : '正在读取采集状态';
  const stop = async () => {
    setStopping(true);
    setStopError('');
    try {
      await onStop();
    } catch (cause) {
      setStopError(cause instanceof Error ? cause.message : '停止采集失败，请重试');
    } finally {
      setStopping(false);
    }
  };
  return <div className="xlModalBackdrop" onMouseDown={onClose}>
    <section className={`xlModal ${styles.modal}`} role="dialog" aria-modal="true" aria-label="抖音直播数据" onMouseDown={(event) => event.stopPropagation()}>
      <header><span><Radio size={17} /><strong>抖音直播数据</strong></span><button type="button" aria-label="关闭抖音数据面板" onClick={onClose}><X size={17} /></button></header>
      <div className={styles.topline}>
        <div className={styles.room}><strong>{roomName}</strong><span className={collecting ? styles.collecting : ''}>{statusLabel}</span></div>
        <div className={styles.activity}><span>累计接收 <strong>{source?.receivedEvents ?? '—'}</strong> 条</span><span>最近事件 {dateTime(source?.lastEventAt)}</span></div>
        <button className={styles.edit} type="button" onClick={onEdit}><Pencil size={14} />修改链接与采集设置</button>
      </div>
      {enabled && source?.lastError && <p className={styles.warning} role="alert">采集提示：{source.lastError}</p>}
      {stopError && <p className={styles.warning} role="alert">{stopError}</p>}
      <div className={styles.controls}>
        <div className={styles.tabs} role="tablist" aria-label="抖音数据分析维度">{TABS.map((item) => <button key={item.id} type="button" role="tab" id={`douyin-tab-${item.id}`} aria-controls={`douyin-panel-${item.id}`} aria-selected={tab === item.id} onClick={() => setTab(item.id)}>{item.label}</button>)}</div>
        <div className={styles.tools}><label>统计周期 <select aria-label="统计周期" value={days} onChange={(event) => setDays(Number(event.target.value) as Period)}>{([7, 30, 90, 365] as const).map((value) => <option key={value} value={value}>近 {value} 天</option>)}</select></label><button type="button" aria-label="立即刷新分析数据" onClick={() => setReload((value) => value + 1)} disabled={refreshing}><RefreshCw size={14} className={refreshing ? styles.spin : ''} />刷新</button></div>
      </div>
      <div className={styles.body} role="tabpanel" id={`douyin-panel-${tab}`} aria-labelledby={`douyin-tab-${tab}`}>
        <p className={styles.updated}>{refreshing && !reports ? '正在读取分析数据…' : `数据更新于 ${dateTime(generatedAt)} · 每 10 秒自动刷新 · 仅统计当前直播间已接收事件`}</p>
        {error && <p className={styles.warning} role="alert">{error}{reports ? '，下次刷新将重试；当前显示上次成功的数据。' : '，正在自动重试。'}</p>}
        {tab === 'live' && reports && <>
          <div className={styles.metrics}><Metric label="周期内接收事件" value={reports.live.summary.receivedEvents} /><Metric label="启动场次" value={reports.live.summary.startedRuns} /><Metric label="运行中场次" value={reports.live.summary.activeRuns} /><Metric label="推流目标启动" value={reports.live.summary.targetStarts} /></div>
          <TrendChart title="直播互动趋势" note="已接收事件随时间的变化" labels={reports.market.trend.map((item) => item.key)} series={[{ label: '互动事件', color: CHART_COLORS[0], values: reports.market.trend.map((item) => item.events) }, { label: '评论', color: CHART_COLORS[1], values: reports.market.trend.map((item) => item.comments) }]} />
          <div className={styles.columns}><Section title="互动事件构成" note="按事件条数统计"><DonutChart centerLabel="互动事件" items={reports.live.eventTypes.map((item) => ({ label: EVENT_LABELS[item.type] || item.type, value: item.events }))} /></Section><Section title="事件来源" note="仅显示已进入系统的数据"><RankBars items={reports.live.eventSources.map((item) => ({ label: item.platform, value: item.events }))} empty="暂无事件来源。" /></Section></div>
          <p className={styles.subnote}>点赞图表按事件条数统计；单条点赞事件可能包含多次点赞。</p>
        </>}
        {tab === 'users' && reports && <>
          <div className={styles.metrics}><Metric label="识别到的用户" value={reports.users.summary.identifiedUsers} /><Metric label="参与用户" value={reports.users.summary.engagedUsers} /><Metric label="重复互动用户" value={reports.users.summary.returningUsers} /><Metric label="评论事件" value={reports.users.summary.comments} /></div>
          <TrendChart title="用户活跃趋势" note="按互动发生日期统计" labels={reports.users.trend.map((item) => item.key)} series={[{ label: '用户', color: CHART_COLORS[1], values: reports.users.trend.map((item) => item.users) }, { label: '事件', color: CHART_COLORS[0], values: reports.users.trend.map((item) => item.events) }]} />
          <div className={styles.columns}><Section title="用户参与" note="识别用户中的参与情况"><PercentRing value={reports.users.summary.engagedUsers} total={reports.users.summary.identifiedUsers} /></Section><Section title="高频互动用户" note="按事件数排列"><RankBars items={reports.users.topUsers.map((item) => ({ label: item.name, value: item.events }))} empty="暂无可识别用户。" /></Section></div>
          <Section title="用户行为分布" note="各行为覆盖的用户数"><RankBars items={reports.users.eventTypes.map((item) => ({ label: item.label, value: item.users, detail: `${item.events} 条事件` }))} empty="等待用户互动事件…" /></Section>
          <p className={styles.subnote}>未带用户标识的事件 {reports.users.summary.anonymousEvents} 条，只计入事件总量。</p>
        </>}
        {tab === 'market' && reports && <>
          <div className={styles.metrics}><Metric label="评论" value={reports.market.summary.comments} /><Metric label="点赞数量" value={reports.market.summary.likes} /><Metric label="关注事件" value={reports.market.summary.follows} /><Metric label="礼物事件" value={reports.market.summary.gifts} /><Metric label="商品点击事件" value={reports.market.summary.productClicks} /><Metric label="订单事件" value={reports.market.summary.orders} /></div>
          <TrendChart title="市场信号趋势" note="从互动和商品事件观察变化" labels={reports.market.trend.map((item) => item.key)} series={[{ label: '互动事件', color: CHART_COLORS[0], values: reports.market.trend.map((item) => item.events) }, { label: '评论', color: CHART_COLORS[1], values: reports.market.trend.map((item) => item.comments) }, { label: '商品点击', color: CHART_COLORS[2], values: reports.market.trend.map((item) => item.productClicks) }]} />
          <div className={styles.columns}><Section title="热门评论话题" note="来自已接收评论的词频"><RankBars items={reports.market.topics.map((item) => ({ label: item.term, value: item.mentions }))} empty="暂无可提取的评论话题。" /></Section><Section title="高频评论" note="观众反复提到的内容">{reports.market.comments.length ? <div className={styles.commentList}>{reports.market.comments.slice(0, 5).map((item) => <div key={item.text}><p>“{item.text}”</p><span>{item.mentions} 次提及 · {item.users} 位用户</span></div>)}</div> : <Empty>暂无评论内容。</Empty>}</Section></div>
          <Section title="商品相关事件" note="需要接入商品点击或订单回传"><RankBars items={reports.market.products.map((item) => ({ label: item.name, value: item.clicks + item.orders, detail: `点击 ${item.clicks} · 订单事件 ${item.orders}` }))} empty="暂无带商品标识的点击或订单事件。" /></Section>
          {reports.market.recommendations.length > 0 && <div className={styles.insight}><strong>运营观察</strong>{reports.market.recommendations.map((item) => <p key={item}>{item}</p>)}</div>}
          <p className={styles.subnote}>商品点击和订单需单独接入平台事件；未接入时显示 0，不代表平台实际成交。话题来自已接收评论。</p>
        </>}
      </div>
      <footer className={styles.footer}><span>{enabled ? '当前直播间 · 北京时间' : '采集已停止，直播间链接仍已保存'}</span><div className={styles.footerActions}><Link href={`${currentTab.href}?roomId=${encodeURIComponent(roomId)}`} target="_blank" rel="noopener noreferrer"><Link2 size={14} />查看完整{currentTab.label}报告</Link><button className={styles.stop} type="button" onClick={() => void stop()} disabled={!enabled || stopping}>{stopping ? <LoaderCircle className={styles.spin} size={14} /> : <CircleStop size={14} />}{stopping ? '正在停止…' : enabled ? '停止采集' : '已停止采集'}</button></div></footer>
    </section>
  </div>;
}
