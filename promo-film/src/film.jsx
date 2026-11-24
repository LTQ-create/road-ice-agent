import React from 'react';
import {
  AbsoluteFill, Composition, Easing, Img, Sequence, interpolate,
  registerRoot, staticFile, useCurrentFrame, useVideoConfig,
} from 'remotion';
import {Audio} from '@remotion/media';
import captions from './captions.json';
import './film.css';
import {AgentFilm} from './agent-film';

const FPS = 30;
const cyan = '#8bdee5';
const amber = '#ffbf78';
const SAMPLE_TIME = 5.4;

function useSeconds() {
  return useCurrentFrame() / useVideoConfig().fps;
}

function move(time, start, end, from = 0, to = 1) {
  return interpolate(time, [start, end], [from, to], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
    easing: Easing.inOut(Easing.cubic),
  });
}

function Art({name, t = 0, rate = 0.003, fit = 'center', opacity = 1}) {
  return <Img
    className="art"
    src={staticFile(`art/${name}.png`)}
    style={{objectPosition: fit, scale: 1.015 + t * rate, opacity}}
  />;
}

function Wiper({t, sweeps}) {
  const sweep = sweeps.find((start) => t >= start && t <= start + 0.94);
  if (sweep === undefined) return null;
  const progress = (t - sweep) / 0.94;
  const rotation = -82 * Math.sin(Math.PI * progress) ** 1.15;
  return <svg className="canvas" viewBox="0 0 1920 1080" style={{opacity: 0.83}}>
    <defs>
      <clipPath id="glass"><path d="M692 156 L1910 13 L1920 727 L1265 666 L902 574Z" /></clipPath>
    </defs>
    <g clipPath="url(#glass)">
      <g transform={`rotate(${rotation} 1575 735)`}>
        <path d="M1575 735 L1600 689 L1763 706" stroke="#081016" strokeWidth="11" fill="none" />
        <path d="M1437 681 L1849 711" stroke="#080c10" strokeWidth="12" strokeLinecap="round" />
        <path d="M1437 679 L1849 709" stroke="#4e6974" strokeWidth="2" strokeLinecap="round" />
      </g>
    </g>
  </svg>;
}

function Cab({closing = false}) {
  const t = useSeconds();
  return <AbsoluteFill>
    <Art name="cab" t={t} rate={closing ? 0.004 : 0.006} fit="43% center" />
    <Wiper t={t} sweeps={closing ? [1.38] : [0.83, 4.53]} />
    <div className="canvas cab-shade"/>
    {closing ? <>
      <span className="tag scene-tag">桥南 · 现场核查结果已回填</span>
      <div className="cab-title closing" style={{opacity: move(t, 0.1, 0.68)}}>
        <div className="eyebrow">路观冰哨</div>
        <h1>这一趟，<br/>先去哪座桥？</h1>
        <div className="pilot">长春首条走廊处于试点方案阶段</div>
      </div>
      <div className="canvas" style={{background: '#080f13', opacity: move(t, 5.6, 6.04)}}/>
    </> : <>
      <span className="tag scene-tag">作业情景演示</span>
      <div className="cab-title" style={{opacity: move(t, 0.18, 0.88)}}>
        <div className="eyebrow">04:00　夜班养护</div>
        <h1 style={{opacity: move(t, 4.75, 5.55)}}>这一趟，<br/>先去哪座桥？</h1>
      </div>
    </>}
  </AbsoluteFill>;
}

function Roads() {
  const t = useSeconds();
  const split = move(t, 1.05, 2.3);
  return <AbsoluteFill>
    <div className="road-half" style={{left: 0}}><Art name="bridge" t={t} rate={0.0036}/></div>
    <div className="road-half" style={{right: 0}}><Art name="ramp" t={t} rate={0.0036}/></div>
    {split < 1 && <Art name="bridge" t={t} rate={0.0036} opacity={1 - split}/>}
    <div className="split-line" style={{opacity: split}}/>
    <div className="canvas lower-shade"/>
    <div className="road-name" style={{left: 100, opacity: move(t, 0.05, 0.55)}}>
      <div className="eyebrow">南侧</div><h2>桥南</h2>
    </div>
    <div className="road-name" style={{left: 1060, opacity: move(t, 2.05, 2.75)}}>
      <div className="eyebrow blue">北侧</div><h2>背阴匝道</h2>
    </div>
    <span className="tag scene-tag">同一场冻雨</span>
  </AbsoluteFill>;
}

function Route({t, bus = false}) {
  const pickup = SAMPLE_TIME;
  const drive = t <= pickup
    ? interpolate(t, [0.9, pickup], [80, 376], {extrapolateLeft: 'clamp'})
    : interpolate(t, [pickup, 9.65], [376, 666], {extrapolateRight: 'clamp'});
  const received = bus && t >= pickup;
  const markerAlpha = move(t, pickup, pickup + 0.28);
  return <svg className="route" viewBox="0 0 730 350" aria-label="桥南与背阴匝道路段示意图">
    <defs>
      <pattern id="map-grid" width="46" height="46" patternUnits="userSpaceOnUse">
        <path d="M46 0H0V46" fill="none" stroke="#4c6570" strokeWidth="1" opacity="0.35"/>
      </pattern>
    </defs>
    <rect width="730" height="350" fill="url(#map-grid)"/>
    <path d="M307 -30 Q290 62 314 118 T303 233 T321 378" fill="none" stroke="#173a4a" strokeWidth="76"/>
    <path d="M48 226 H681 M135 225 C135 156 240 153 294 130 C349 107 396 101 650 101 M544 101 Q554 152 549 226"
      fill="none" stroke="#2e454e" strokeWidth="23" strokeLinecap="round"/>
    <path d="M48 226 H681 M135 225 C135 156 240 153 294 130 C349 107 396 101 650 101 M544 101 Q554 152 549 226"
      fill="none" stroke="#617b85" strokeWidth="2.5" strokeLinecap="round"/>
    <path d="M225 226 H436" fill="none" stroke={cyan} strokeWidth="16" opacity="0.18" strokeLinecap="round"/>
    <path d="M225 226 H436" fill="none" stroke={cyan} strokeWidth="4" strokeLinecap="round"/>
    <text x="84" y="56" fill="#9bafb8" fontSize="23">北 ↑</text>
    <text x="650" y="73" textAnchor="end" fill="#9bafb8" fontSize="29">背阴匝道</text>
    <text x="246" y="304" fill={cyan} fontSize="30" fontWeight="700">桥南</text>
    {!bus && <circle cx="376" cy="226" r="10" fill={cyan} stroke="#0b151c" strokeWidth="4"/>}
    {bus && <>
      <path d="M64 226 H666" fill="none" stroke="#76bcc5" strokeDasharray="5 9" strokeWidth="2"/>
      <path d="M662 219 l10 7 -10 7" stroke={cyan} strokeWidth="3" fill="none"/>
      <text x="48" y="140" fill="#bfd3d9" fontSize="29">公交原线路</text>
      {received && <g opacity={markerAlpha}>
        <circle cx="376" cy="226" r={move(t, pickup, pickup + 1.0, 19, 32)} fill="none" stroke={amber} strokeWidth="3" opacity="0.72"/>
        <circle cx="376" cy="226" r="11" fill={amber} stroke="#151b20" strokeWidth="3"/>
        <path d="M392 246 L416 269 H434" fill="none" stroke={amber} strokeWidth="2"/>
        <text x="445" y="280" fill={amber} fontSize="30" fontWeight="700">路温实测点</text>
      </g>}
      <g transform={`translate(${drive} 225)`}>
        <path d="M0 -2 V-32" stroke={cyan} strokeWidth="2"/>
        <rect x="-31" y="-64" width="62" height="32" rx="6" fill={cyan}/>
        <path d="M-21 -56 H20 V-48 H-21Z" fill="#173440"/>
        <circle cx="-18" cy="-32" r="6" fill="#101f26" stroke={cyan} strokeWidth="2"/>
        <circle cx="18" cy="-32" r="6" fill="#101f26" stroke={cyan} strokeWidth="2"/>
      </g>
    </>}
  </svg>;
}

function Forecast() {
  const t = useSeconds();
  const chart = move(t, 3.6, 4.34);
  const plotted = move(t, 4.4, 8.8);
  const paper = move(t, 3.5, 4.35, 1, 0);
  return <AbsoluteFill className="system-bg">
    {paper > 0 && <div className="canvas" style={{opacity: paper}}>
      <Art name="map" t={t} rate={0.035}/>
      <div className="canvas lower-shade"/>
    </div>}
    <div className="screen" style={{opacity: chart}}>
      <div className="system-heading">
        <div className="eyebrow blue">路观冰哨 · 桥南情景示意</div>
        <h2>未来半小时，桥南路温预计下降</h2>
      </div>
      <div className="forecast-grid">
        <div className="panel forecast-panel">
          <div className="panel-label">路段示意</div>
          <Route t={t}/>
        </div>
        <div className="panel forecast-panel">
          <div className="panel-label">路表温度趋势<span>固定站 ＋ 气象数据</span></div>
          <svg className="forecast-chart" viewBox="0 0 880 342" aria-label="路表温度预测曲线向冻结条件靠近">
            <defs><clipPath id="trend-reveal"><rect width={66 + plotted * 767} height="342"/></clipPath></defs>
            <path d="M66 36V268H832 M66 105H832 M66 173H832" fill="none" stroke="#42616c" strokeWidth="1.5"/>
            <path d="M66 234H832" fill="none" stroke={amber} opacity="0.65" strokeDasharray="5 7" strokeWidth="2"/>
            <text x="828" y="255" fill={amber} textAnchor="end" fontSize="22">接近冻结条件</text>
            <path d="M66 79 C190 94 213 134 325 151 S541 196 626 204 S735 222 832 227"
              stroke={cyan} strokeWidth="5" fill="none" strokeDasharray="13 8" clipPath="url(#trend-reveal)"/>
            <circle cx="66" cy="79" r="7" fill={cyan}/>
            <text x="66" y="312" fill="#a5bcc4" fontSize="26">现在</text>
            <text x="832" y="312" fill="#a5bcc4" textAnchor="end" fontSize="26">＋30 分钟</text>
          </svg>
        </div>
      </div>
      <div className="line-status" style={{opacity: move(t, 8.0, 8.5)}}>
        <span className="dot amber-dot"/> 桥南 · 干湿和实测路温待补
      </div>
    </div>
    {t < 4.34 && <div className="paper-title" style={{opacity: move(t, 0.18, 0.8) * paper}}>
      <div className="eyebrow">桥南 · 巡查图</div><h2>路观冰哨</h2>
    </div>}
  </AbsoluteFill>;
}

function Observation({bus = false}) {
  const t = useSeconds();
  const confirmed = t >= (bus ? SAMPLE_TIME : 1.45);
  const opacity = move(t, 0.0, 0.35);
  return <AbsoluteFill className="system-bg">
    <div className="screen" style={{opacity}}>
      <div className="system-heading">
        <div className="eyebrow blue">桥南 · 按需补测</div>
        <h2>{bus ? '公交沿原线路补测路温' : '用已有摄像头查干湿'}</h2>
      </div>
      <div className="observations">
        <div className="observation-picture">
          <Art name={bus ? 'bus' : 'camera'} t={t} rate={bus ? 0.009 : 0}/>
          <span className="tag picture-tag">{bus ? '顺路公交 · 车载测温' : '桥头既有摄像头 · 情景示意'}</span>
          {!bus && confirmed && <div className="camera-target" style={{opacity: move(t, 1.45, 1.95)}}/>}
        </div>
        <div className="panel observation-panel">
          {bus ? <>
            <div className="panel-label">公交过桥采样<span>路段示意</span></div>
            <Route t={t} bus/>
          </> : <div className="camera-result">
            <div className="eyebrow blue">摄像头观测</div>
            <div className="observation-result" style={{opacity: move(t, 1.45, 1.9)}}>桥面湿润</div>
          </div>}
          <div className="panel-foot">
            <span className={bus && confirmed ? 'blue' : ''}><span className={bus && confirmed ? 'dot' : 'dot amber-dot'}/>
            {bus && confirmed ? '路温已采到 · 待校验' : '路温待核'}</span>
            <span>桥南 · 待核</span>
          </div>
        </div>
      </div>
      {bus && <div className="observed-so-far">
        <span><span className="dot"/>摄像头已查到桥面湿润</span>
      </div>}
    </div>
  </AbsoluteFill>;
}

function Queue() {
  const t = useSeconds();
  const sort = move(t, 7.2, 8.12);
  const crossing = Math.sin(Math.PI * sort);
  const draft = move(t, 9.15, 9.65);
  const passed = t >= 4.35;
  const labels = ['路段', '方向', '时间', '报文质量'];
  return <AbsoluteFill className="system-bg">
    <div className="screen">
      <div className="system-heading">
        <div className="eyebrow blue">桥南 · 证据研判</div>
        <h2>{t >= 7.95 ? '建议先查桥南' : '观测先匹配，再进入研判'}</h2>
      </div>
      <div className="queue-grid">
        <div className="panel queue-panel">
          <div className="panel-label">桥南采样报文</div>
          <div className="checks">
            {labels.map((label, i) => <div className="check" key={label}>
              <span style={{color: t >= 0.75 + i * 0.99 ? cyan : '#6a8692'}}>
                {t >= 0.75 + i * 0.99 ? '✓' : '◌'}
              </span> {label}
            </div>)}
          </div>
          <div className="evidence">
            <div><span>既有摄像头</span><strong>桥面湿润</strong></div>
            <div style={{opacity: passed ? 1 : 0.45}}>
              <span>公交实测</span><strong>{passed ? '低路表温度' : '路温待校验'}</strong>
            </div>
          </div>
          <div className="panel-foot"><span className={passed ? 'blue' : ''}>{passed ? '质量校验通过' : '正在校验观测'}</span></div>
        </div>
        <div className="panel queue-panel">
          <div className="panel-label">核查队列<span>情景示意</span></div>
          <div className="queue-stack">
            <div className="queue-row" style={{translate: `${28 * crossing}px ${168 * sort}px`, opacity: 1 - 0.55 * crossing}}>
              <div><strong>背阴匝道</strong><span>证据仍缺</span></div><b>待核</b>
            </div>
            <div className={t >= 7.2 ? 'queue-row priority' : 'queue-row'}
              style={{translate: `${-12 * crossing}px ${168 * (1 - sort)}px`}}>
              <div><strong>桥南</strong><span>{passed ? '湿润 ＋ 低路表温度' : '湿润 · 路温待核'}</span></div>
              <b>{t >= 7.2 ? '优先核查 ↑' : '待核'}</b>
            </div>
          </div>
          <div className="panel-foot"><span style={{opacity: draft}} className="gold">工单草稿 · 等待值班员确认</span></div>
        </div>
      </div>
    </div>
  </AbsoluteFill>;
}

function Dispatch() {
  const t = useSeconds();
  const onsite = t >= 6.10;
  const filed = t >= 10.35;
  const label = onsite
    ? '养护员现场核验'
    : (t >= 4.2 ? '已派工 · 先查桥南' : (t >= 2.65 ? '值班员已确认' : '值班员核对观测依据'));
  return <AbsoluteFill>
    <Art key={onsite ? 'field' : 'dispatch'} name={onsite ? 'field' : 'dispatch'} t={onsite ? t - 6.1 : t} rate={0.009}/>
    <div className="canvas left-shade"/>
    <span className="tag scene-tag">桥南 · 作业情景演示</span>
    <div className="dispatch-copy">
      <div className="eyebrow">{onsite ? '养护工区' : '值班室'}</div>
      <h2>{label}</h2>
      <div className="dispatch-line" style={{width: move(t, 0.15, 0.8, 0, 96)}}/>
      {filed && <div className="field-record" style={{opacity: move(t, 10.35, 10.68)}}>
        <span>桥南工单</span>
        <strong>现场核查结果已回填</strong>
      </div>}
    </div>
  </AbsoluteFill>;
}

function Replay() {
  const t = useSeconds();
  const x = 320;
  const width = 1150;
  const max = 1.2;
  const ticks = [0, 0.4, 0.8, 1.2];
  return <AbsoluteFill className="replay">
    <div className="report">
      <div className="eyebrow">历史回放 · 美国爱荷华</div>
      <h2>30 分钟路温预测误差</h2>
      <p className="method">用同一站点较早记录模拟同路段车载补测</p>
      <svg className="bars" viewBox="0 0 1700 405" aria-label="平均绝对误差从补测前 1.07 摄氏度降至补测后 0.70 摄氏度">
        {ticks.map((value) => <g key={value}>
          <path d={`M${x + value / max * width} 42 V353`} stroke="#b7c2bf" strokeWidth="1.5"/>
          <text x={x + value / max * width} y="390" textAnchor="middle" fontSize="28" fill="#425c62">
            {value === 1.2 ? '1.2°C' : value}
          </text>
        </g>)}
        {[{value: 1.07, label: '补测前', fill: '#597783', y: 102, start: 0.7},
          {value: 0.70, label: '补测后', fill: '#17666d', y: 251, start: 2.25}].map((row) => {
          const drawn = move(t, row.start, row.start + 1.15, 0, row.value / max * width);
          return <g key={row.label}>
            <text x="0" y={row.y + 55} fontSize="38" fontWeight="700" fill="#23414b">{row.label}</text>
            <rect x={x} y={row.y} width={drawn} height="79" rx="4" fill={row.fill}/>
            <text x={x + drawn + 22} y={row.y + 55} fontSize="46" fontWeight="700" fill="#0f353d"
              opacity={move(t, row.start + 0.65, row.start + 1.17)}>
              {row.value.toFixed(2)}°C
            </text>
          </g>;
        })}
      </svg>
      <div className="replay-foot"><span>指标为平均绝对误差（MAE）</span><span>正式稿第 19 页 · 71,463 个近冰点窗口</span></div>
    </div>
  </AbsoluteFill>;
}

function Captions() {
  const ms = useSeconds() * 1000;
  const cue = captions.find(({startMs, endMs}) => ms >= startMs && ms < endMs);
  return cue ? <div className="captions"><span>{cue.text}</span></div> : null;
}

const scenes = [
  {start: 0, end: 9, name: '夜班出车', component: Cab},
  {start: 9, end: 20, name: '桥面与背阴匝道', component: Roads},
  {start: 20, end: 32, name: '半小时路温预测', component: Forecast},
  {start: 32, end: 38, name: '已有摄像头查干湿', component: Observation},
  {start: 38, end: 48, name: '公交顺路补测', component: Observation, props: {bus: true}},
  {start: 48, end: 61, name: '证据校验与核查排序', component: Queue},
  {start: 61, end: 73, name: '值班员派工与现场核查', component: Dispatch},
  {start: 73, end: 84, name: '爱荷华历史回放', component: Replay},
  {start: 84, end: 90, name: '片名与长春试点状态', component: Cab, props: {closing: true}},
];

function Film({core = false}) {
  const {fps} = useVideoConfig();
  return <AbsoluteFill className="film">
    {scenes.filter(({start}) => !core || (start >= 32 && start < 61))
      .map(({start, end, name, component: Scene, props}) => (
        <Sequence key={name} name={name} from={(start - (core ? 32 : 0)) * fps} durationInFrames={(end - start) * fps}>
          <Scene {...props}/>
        </Sequence>
      ))}
    {!core && <>
      <Sequence name="中文字幕"><Captions/></Sequence>
      <Audio src={staticFile('mix.wav')}/>
    </>}
  </AbsoluteFill>;
}

registerRoot(() => <>
  <Composition id="RoadIceAgentPromo" component={AgentFilm} width={1920} height={1080} fps={30} durationInFrames={2700}/>
  <Composition id="PromoFilm" component={Film} width={1920} height={1080} fps={FPS} durationInFrames={90 * FPS}/>
  <Composition id="EvidenceSilent" component={Film} width={1920} height={1080} fps={FPS} durationInFrames={29 * FPS}
    defaultProps={{core: true}}/>
</>);
