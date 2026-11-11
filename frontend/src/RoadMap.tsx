import { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { RiskLevel, Run } from './types';

export const riskColors: Record<RiskLevel, string> = {
  low: '#218e76', watch: '#d49a27', high: '#d35e58', unknown: '#a9b4bf',
};
const point = ([longitude, latitude]: [number, number]): L.LatLngTuple => [latitude, longitude];
const escapeHtml = (value: string) => value.replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]!);

export function RoadMap({ run, selected, onSelect }: { run: Run; selected: string; onSelect: (id: string) => void }) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const layers = useRef<L.LayerGroup | null>(null);
  const select = useRef(onSelect);
  select.current = onSelect;

  useEffect(() => {
    if (!container.current) return;
    const instance = L.map(container.current, { zoomControl: false, attributionControl: false, scrollWheelZoom: false, minZoom: 12, maxZoom: 19 });
    const bounds = L.latLngBounds(run.roads.features.flatMap(feature => feature.geometry.coordinates.map(point)));
    instance.fitBounds(bounds, { padding: [65, 60] });
    L.control.zoom({ position: 'bottomright' }).addTo(instance);
    layers.current = L.layerGroup().addTo(instance);
    map.current = instance;
    const resize = new ResizeObserver(() => instance.invalidateSize());
    resize.observe(container.current);
    return () => { resize.disconnect(); instance.remove(); map.current = null; layers.current = null; };
  }, [run.run_id]);

  useEffect(() => {
    const group = layers.current;
    if (!group) return;
    group.clearLayers();
    for (const feature of run.roads.features) {
      const id = feature.properties.road_id;
      const level = run.assessment.risks.find(risk => risk.road_id === id)!.risk_level;
      const coordinates = feature.geometry.coordinates.map(point);
      L.polyline(coordinates, { color: '#ffffff', weight: id === selected ? 20 : 16, opacity: 1 }).addTo(group);
      if (id === selected) L.polyline(coordinates, { color: riskColors[level], weight: 16, opacity: 0.16 }).addTo(group);
      L.polyline(coordinates, { color: riskColors[level], weight: id === selected ? 9 : 7, lineCap: 'round', opacity: 1 })
        .on('click', () => select.current(id)).addTo(group);
      const midpoint = coordinates[Math.floor(coordinates.length / 2)];
      L.marker(midpoint, {
        icon: L.divIcon({ className: 'road-label-host', html: `<button class="road-label ${id === selected ? 'selected' : ''}">${escapeHtml(id)}<span>${escapeHtml(feature.properties.name)}</span></button>`, iconAnchor: [-12, 20] }),
        keyboard: false,
      }).on('click', () => select.current(id)).addTo(group);
    }
    for (const fixed of run.roads.fixed_points) {
      L.marker(point(fixed.coordinates), { icon: L.divIcon({ className: 'fixed-marker-host', html: `<span class="fixed-marker" title="${escapeHtml(fixed.name)}"><i></i></span>`, iconSize: [22, 22], iconAnchor: [11, 11] }) }).addTo(group);
    }
    L.polyline(run.roads.mobile_route.map(point), { color: '#4a81b8', weight: 2, dashArray: '5 8', opacity: 0.6, interactive: false }).addTo(group);
    const location = run.roads.mobile_route[run.mobile_position_index];
    L.marker(point(location), {
      icon: L.divIcon({ className: 'vehicle-marker-host', html: '<div class="vehicle-marker"><svg viewBox="0 0 24 24"><path d="m5 8 2-4h10l2 4v10H5V8Zm0 3h14M8 15h1m6 0h1M7 18v2m10-2v2"/></svg></div><span class="vehicle-label">M01 · 模拟巡检车</span>', iconSize: [36, 36], iconAnchor: [18, 18] }),
      zIndexOffset: 1000,
    }).addTo(group);
  }, [run, selected]);

  return <div className="map-canvas" ref={container} aria-label="六路段示意风险地图" data-testid="road-map" />;
}
