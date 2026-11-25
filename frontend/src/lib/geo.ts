import type { RoadNetwork } from '../types';

/* 离线投影：把示意路网经纬度投到 SVG 画布（等距圆柱 + 纬度余弦校正），无需任何在线瓦片。 */
export interface Projector {
  width: number;
  height: number;
  p: (c: [number, number]) => [number, number];
}

export function makeProjector(net: RoadNetwork, width = 1000, pad = 90): Projector {
  const pts: [number, number][] = [
    ...net.features.flatMap(f => f.geometry.coordinates),
    ...net.mobile_route,
  ];
  const lons = pts.map(p => p[0]);
  const lats = pts.map(p => p[1]);
  const minLon = Math.min(...lons), maxLon = Math.max(...lons);
  const minLat = Math.min(...lats), maxLat = Math.max(...lats);
  const k = Math.cos(((minLat + maxLat) / 2) * (Math.PI / 180));
  const spanX = (maxLon - minLon) * k;
  const spanY = maxLat - minLat;
  const scale = (width - pad * 2) / spanX;
  const height = Math.round(spanY * scale + pad * 2);
  return {
    width,
    height,
    p: ([lon, lat]) => [pad + (lon - minLon) * k * scale, pad + (maxLat - lat) * scale],
  };
}

export const pathD = (pts: [number, number][]) =>
  pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');

/** 平滑折线（Catmull-Rom → Bezier），让示意路网更像真实道路线形。 */
export function smoothD(pts: [number, number][]) {
  if (pts.length < 3) return pathD(pts);
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[i + 2] ?? p2;
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += ` C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}

export function midpoint(pts: [number, number][]): [number, number] {
  const mid = Math.floor(pts.length / 2);
  if (pts.length % 2) return pts[mid];
  return [(pts[mid - 1][0] + pts[mid][0]) / 2, (pts[mid - 1][1] + pts[mid][1]) / 2];
}
