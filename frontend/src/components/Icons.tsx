/** 品牌标：冰晶 + 哨塔视线，纯矢量离线绘制。 */
export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" aria-hidden="true">
      <defs>
        <linearGradient id="bm-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#7dd3fc" />
          <stop offset="1" stopColor="#38bdf8" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="38" height="38" rx="10" fill="#0c1524" stroke="url(#bm-g)" strokeOpacity=".45" />
      <g stroke="url(#bm-g)" strokeWidth="2" strokeLinecap="round" fill="none">
        <path d="M20 8v24M9.6 14l20.8 12M9.6 26l20.8-12" opacity=".9" />
        <path d="M17 10.5l3 2.5 3-2.5M17 29.5l3-2.5 3 2.5" />
      </g>
      <circle cx="20" cy="20" r="3.4" fill="#0c1524" stroke="#f59e0b" strokeWidth="1.9" />
    </svg>
  );
}
