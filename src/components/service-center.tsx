'use client';

import Link from 'next/link';
import { useEffect, useId, useRef, useState } from 'react';
import { Activity, BarChart3, BookOpenText, ChevronRight, LifeBuoy, Rocket, TrendingUp, UsersRound, X } from 'lucide-react';
import { API_BASE } from '@/lib/api';
import styles from './service-center.module.css';

const resources = [
  { href: '/updates', label: '版本更新', description: '版本检测与自动升级状态', icon: Rocket },
  { href: '/help', label: '操作手册', description: '各功能模块的图文操作说明', icon: BookOpenText },
  { href: '/reports', label: '运行报告', description: '直播 API 用量与积分记录', icon: BarChart3 },
  { href: '/live-analytics', label: '直播分析报告', description: '开播、推流与已接收互动数据', icon: Activity },
  { href: '/user-analytics', label: '用户分析', description: '互动用户、回访与参与行为', icon: UsersRound },
  { href: '/market-insights', label: '市场洞察', description: '商品表现、平台渠道与评论话题', icon: TrendingUp },
];

export function ServiceCenter({ open, onClose }: { open: boolean; onClose: () => void }) {
  const titleId = useId();
  const drawerRef = useRef<HTMLElement>(null);
  const [overview, setOverview] = useState<{ summary: { roomCount: number; startedRuns: number; durationSeconds: number; receivedEvents: number; interactiveUsers: number; comments: number; likes: number; gifts: number; productClicks: number; orders: number } } | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setOverviewLoading(true);
    fetch(`${API_BASE}/api/v1/business-analytics/overview`, { cache: 'no-store' })
      .then((response) => response.ok ? response.json() as Promise<typeof overview> : null)
      .then((value) => { if (!cancelled) setOverview(value); })
      .catch(() => { if (!cancelled) setOverview(null); })
      .finally(() => { if (!cancelled) setOverviewLoading(false); });
    return () => { cancelled = true; };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const previousOverflow = document.body.style.overflow;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.style.overflow = 'hidden';
    drawerRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (event.key !== 'Tab' || !drawerRef.current) return;
      const focusable = Array.from(drawerRef.current.querySelectorAll<HTMLElement>('a, button:not(:disabled)'));
      if (event.shiftKey && document.activeElement === focusable[0]) { event.preventDefault(); focusable.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === focusable.at(-1)) { event.preventDefault(); focusable[0]?.focus(); }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener('keydown', handleKeyDown);
      previousFocus?.focus();
    };
  }, [open, onClose]);

  if (!open) return null;
  return <div className={styles.backdrop} onMouseDown={onClose}>
    <section ref={drawerRef} className={styles.drawer} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} onMouseDown={(event) => event.stopPropagation()}>
      <header className={styles.header}>
        <div className={styles.headerIcon}><LifeBuoy size={19} /></div>
        <div><span>资源中心</span><h2 id={titleId}>服务与支持</h2></div>
        <button className={styles.closeButton} type="button" aria-label="关闭服务与支持" onClick={onClose}><X size={18} /></button>
      </header>
      <div className={styles.content}>
        <section className={styles.liveOverview} aria-label="直播总览">
          <div className={styles.resourceHeading}><h3>直播总览</h3><span>{overviewLoading ? '读取中…' : overview ? `${overview.summary.roomCount} 个直播间` : '暂不可用'}</span></div>
          {overview && <div className={styles.overviewGrid}>
            <span><strong>{overview.summary.startedRuns}</strong><small>开播场次</small></span>
            <span><strong>{Math.floor(overview.summary.durationSeconds / 3600)}h</strong><small>累计时长</small></span>
            <span><strong>{overview.summary.receivedEvents}</strong><small>互动事件</small></span>
            <span><strong>{overview.summary.interactiveUsers}</strong><small>互动用户</small></span>
            <span><strong>{overview.summary.comments}</strong><small>评论</small></span>
            <span><strong>{overview.summary.likes}</strong><small>点赞</small></span>
            <span><strong>{overview.summary.gifts}</strong><small>礼物</small></span>
            <span><strong>{overview.summary.productClicks}</strong><small>商品点击</small></span>
            <span><strong>{overview.summary.orders}</strong><small>订单</small></span>
          </div>}
        </section>
        <section className={styles.resources} aria-label="更新、学习与报告">
          <div className={styles.resourceHeading}><h3>更新、学习与报告</h3></div>
          <div className={styles.resourceList}>{resources.map((item) => {
            const Icon = item.icon;
            return <article className={styles.resourceItem} key={item.href}>
              <Link href={item.href} onClick={onClose}>
                <span className={styles.resourceIcon}><Icon size={18} /></span>
                <span className={styles.resourceCopy}><strong>{item.label}</strong><small>{item.description}</small></span>
                <ChevronRight size={17} />
              </Link>
            </article>;
          })}</div>
        </section>
      </div>
    </section>
  </div>;
}
