import React from 'react';
import {
  AbsoluteFill, CanvasImage, Easing, Interactive, Sequence, Track, interpolate,
  staticFile, useCurrentFrame, useVideoConfig,
} from 'remotion';
import {Audio} from '@remotion/media';
import captions from './agent-captions.json';
import './agent-film.css';

const teal = '#8de9cf';
const amber = '#f1bb73';
const mainRoad = 'M-42 629 C125 628 211 551 289 512 S469 492 617 483 S859 439 1137 417';
const rampRoad = 'M179 570 C178 395 263 292 435 260 C580 231 625 324 775 297 S997 185 1149 197';
const crossing = 'M421 494 C485 489 551 489 650 479';

function useTime() {
  return useCurrentFrame() / useVideoConfig().fps;
}

function enter(time, start, finish, from = 0, to = 1) {
  return interpolate(time, [start, finish], [from, to], {
    easing: Easing.bezier(0.22, 1, 0.36, 1),
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
}

function Photo({asset, position = 'center', scale = 1}) {
  return (
    <CanvasImage
      className="af-photo"
      src={staticFile('art/' + asset + '.png')}
      style={{width: '100%', height: '100%', objectFit: 'cover', objectPosition: position, scale}}
    />
  );
}

function Vehicle({x, y, color = teal, bus = false}) {
  return (
    <g transform={'translate(' + x + ' ' + y + ')'} fill={color}>
      <path d="M0 -8V-26" stroke={color} strokeWidth="3"/>
      <rect x={bus ? -35 : -25} y="-65" width={bus ? 70 : 50} height="34" rx="7"/>
      <rect x="-18" y="-58" width={bus ? 41 : 30} height="9" rx="2" fill="#0c2830"/>
      <circle cx="-16" cy="-31" r="6" stroke={color} strokeWidth="3" fill="#0c2830"/>
      <circle cx="16" cy="-31" r="6" stroke={color} strokeWidth="3" fill="#0c2830"/>
      <circle r="6" fill={color}/>
    </g>
  );
}

function Station({x, y, name, opacity}) {
  return (
    <g opacity={opacity} transform={'translate(' + x + ' ' + y + ')'}>
      <circle r="36" fill={teal} opacity=".10" stroke={teal} strokeWidth="2"/>
      <circle r="10" fill="#132a32" stroke={teal} strokeWidth="4"/>
      <path d="M0 16v16" stroke={teal} strokeWidth="2"/>
      <text y="62" textAnchor="middle" fontSize="25" fill="#c4ded7">{name}</text>
    </g>
  );
}

const streets = [
  'M53 -20L142 146 127 266 34 330 -28 489',
  'M163 -17L223 146 212 221 161 347 230 443',
  'M298 -32L321 117 335 182 291 283 362 358 332 438',
  'M-19 122L117 110 235 84 358 102 458 118',
  'M-21 256L126 252 259 211 389 196 500 195',
  'M-30 433L91 386 208 375 372 401 504 360',
  'M646 -9L665 119 652 175 748 226 766 365 828 435 777 530 821 645 894 729',
  'M790 -17L835 134 824 237 949 291 946 396 990 480 953 560 1033 736',
  'M959 -12L982 83 1034 140 1039 322 1131 382',
  'M635 125L776 107 908 80 1118 84',
  'M609 354L720 340 896 323 1120 334',
  'M652 580L761 548 907 527 1095 511',
  'M672 677L793 654 962 638 1117 619',
];

function Corridor({t = 0, overview = false, bus = false, finished = false, approved = false}) {
  const warning = overview ? enter(t, 0.4, 2.7) : 0;
  const busX = interpolate(t, [0.55, 5.8, 8], [264, 548, 818], {
    extrapolateLeft: 'clamp', extrapolateRight: 'clamp',
  });
  const selected = !overview;
  const dispatchTravel = approved ? enter(t, 1.84, 4.68) : 0;
  return (
    <svg className="af-map" viewBox="0 0 1100 720" role="img" aria-label="桥南与背阴匝道示意图">
      <defs>
        <pattern id="af-map-grid" width="48" height="48" patternUnits="userSpaceOnUse">
          <path d="M48 0H0V48" stroke="#24414a" strokeWidth="1" opacity=".55" fill="none"/>
        </pattern>
        <pattern id="af-warning-hatch" width="17" height="17" patternUnits="userSpaceOnUse">
          <path d="M0 17L17 0" stroke={amber} strokeWidth="2" opacity=".23"/>
        </pattern>
        <radialGradient id="af-map-bg">
          <stop stopColor="#183740"/>
          <stop offset="1" stopColor="#0c202a"/>
        </radialGradient>
      </defs>
      <rect width="1100" height="720" fill="url(#af-map-bg)"/>
      <rect width="1100" height="720" fill="url(#af-map-grid)"/>
      <g fill="none" stroke="#304c54" strokeWidth="2.3">
        {streets.map((street) => <path key={street} d={street}/>)}
      </g>
      <path d="M605 -62 C414 151 688 181 572 347 S432 560 528 790"
        stroke="#102933" strokeWidth="126" fill="none"/>
      <path d="M605 -62 C414 151 688 181 572 347 S432 560 528 790"
        stroke="#214c5d" strokeWidth="2" fill="none" strokeDasharray="3 14" opacity=".85"/>
      {overview && (
        <ellipse cx="552" cy="382" rx={warning * 493} ry={warning * 235}
          transform="rotate(-9 552 382)" fill="url(#af-warning-hatch)"
          stroke={amber} strokeWidth="3" strokeDasharray="11 11" opacity={warning * (1 - enter(t, 5, 7, 0, 0.55))}/>
      )}
      <g fill="none" strokeLinecap="round">
        <path d={rampRoad} stroke="#0b1820" strokeWidth="29"/>
        <path d={rampRoad} stroke="#64777a" strokeWidth="13"/>
        <path d={rampRoad} stroke="#b4b5a1" strokeWidth="1.7" strokeDasharray="7 12" opacity=".43"/>
        <path d={mainRoad} stroke="#091821" strokeWidth="36"/>
        <path d={mainRoad} stroke="#819093" strokeWidth="19"/>
        <path d={mainRoad} stroke="#d4d6b6" strokeWidth="2" strokeDasharray="11 12" opacity=".6"/>
        <path d={crossing} stroke={selected ? teal : amber} strokeWidth="26" opacity={selected ? .19 : .16}/>
        <path d={crossing} stroke={selected ? teal : amber} strokeWidth="5" opacity={selected ? 1 : .45}/>
        <path d="M662 306Q763 330 920 267" stroke={amber} strokeWidth="5"
          opacity={finished ? .86 : .51} strokeDasharray="8 7"/>
      </g>
      <Station x={221} y={542} name="固定站 A" opacity={overview ? enter(t, 5.36, 6.03) : 0.75}/>
      <Station x={924} y={430} name="固定站 B" opacity={overview ? enter(t, 5.62, 6.27) : 0.75}/>
      {overview && (
        <g opacity={enter(t, 6.07, 6.72)} fill="none">
          <path d="M393 644v12H691v-12" stroke={amber} strokeWidth="2" strokeDasharray="5 6"/>
          <text x="542" y="693" fill={amber} textAnchor="middle" fontSize="28" fontWeight="700">桥南现场观测待补</text>
        </g>
      )}
      <g fill="#e4efea" fontWeight="600">
        <text x="779" y="235" fontSize="35">背阴匝道</text>
        <text x="468" y="557" fontSize="39">桥南</text>
      </g>
      {finished && (
        <g fontSize="29" fontWeight="700">
          <text x="469" y="605" fill={teal}>已核查</text>
          <text x="780" y="188" fill={amber}>待核</text>
        </g>
      )}
      {approved && (
        <>
          <path d="M222 553C328 490 401 491 548 486" fill="none" stroke={teal} strokeWidth="4" strokeDasharray="6 8"/>
          <Vehicle x={222 + 326 * dispatchTravel} y={553 - 67 * dispatchTravel}/>
          <text x="468" y="605" fill={teal} fontSize="29" fontWeight="700">已派工</text>
        </>
      )}
      <g opacity={selected ? .94 : .38}>
        <circle cx="548" cy="486" r="19" fill="#132b33" stroke={teal} strokeWidth="2"/>
        <circle cx="548" cy="486" r="7" fill={teal}/>
      </g>
      {overview && t >= 7.15 && (
        <g opacity={enter(t, 7.15, 7.6)}>
          <Vehicle x={enter(t, 7.3, 9.45, 48, 176)} y={enter(t, 7.3, 9.45, 620, 581)} color={amber}/>
          <text x="45" y="693" fontSize="25" fill="#efd5b0">巡查车辆</text>
        </g>
      )}
      {bus && (
        <>
          <path d="M241 546 C337 470 443 494 548 486 S714 472 852 443"
            fill="none" stroke={teal} strokeWidth="3" strokeDasharray="4 10" opacity=".75"/>
          <text x="310" y="429" fontSize="28" fill={teal}>公交原线路</text>
          <Vehicle x={busX} y={interpolate(busX, [264, 548, 818], [524, 486, 448])} bus/>
          {t >= 5.8 && (
            <g opacity={enter(t, 5.8, 6.1)}>
              <circle cx="548" cy="486" r={enter(t, 5.8, 6.4, 17, 33)} stroke={amber} strokeWidth="3" fill="none"/>
              <circle cx="548" cy="486" r="9" fill={amber}/>
              <path d="M560 499L596 539H633" fill="none" stroke={amber} strokeWidth="2"/>
              <text x="651" y="549" fill={amber} fontSize="33" fontWeight="700">−1°C</text>
            </g>
          )}
        </>
      )}
      <path d="M1036 107V61l-9 16m9-16 9 16" stroke="#c2d2cc" strokeWidth="2" fill="none"/>
      <text x="1036" y="47" textAnchor="middle" fontSize="23" fill="#c2d2cc">北</text>
    </svg>
  );
}

function Coverage() {
  const t = useTime();
  return (
    <>
      <div className="af-opening-map" style={{scale: 1.015 + Math.min(t, 10) * 0.003}}>
        <Corridor t={t} overview/>
      </div>
      <div className="af-opening">
        <div className="af-eyebrow">冬季道路巡查</div>
        <Interactive.H1 name="开场标题">一场冻雨</Interactive.H1>
        <div className="af-sources">
          <div style={{opacity: enter(t, 1.55, 2.35)}}><i/>区域气象预警</div>
          <div style={{opacity: enter(t, 5.4, 6.15)}}><i/>固定站观测</div>
          <div style={{opacity: enter(t, 7.25, 8.1)}}><i/>现场巡查</div>
        </div>
      </div>
    </>
  );
}

function Comparison() {
  const t = useTime();
  return (
    <>
      <div className="af-compare">
        <div className="af-road"><Photo asset="bridge" position="52% center" scale={1.04 + t * .003}/></div>
        <div className="af-road"><Photo asset="ramp" position="52% center" scale={1.04 + t * .003}/></div>
      </div>
      <div className="af-compare-shade"/>
      <div className="af-road-ids">
        <div><strong>桥南</strong><span>干湿、路温待核</span></div>
        <div><strong>背阴匝道</strong><span>干湿、路温待核</span></div>
      </div>
      <div className="af-question" style={{opacity: enter(t, 7.75, 8.6), translate: '0 ' + enter(t, 7.75, 8.6, 14, 0) + 'px'}}>
        <Interactive.H2 name="痛点提问">哪一段先查？</Interactive.H2>
      </div>
    </>
  );
}

function Product() {
  const t = useTime();
  return (
    <>
      <div className="af-opening-map af-brand-map" style={{opacity: enter(t, 0, .58, .48, 1)}}>
        <Corridor/>
      </div>
      <div className="af-opening af-brand" style={{opacity: enter(t, .16, .76), translate: '0 ' + enter(t, .16, .76, 17, 0) + 'px'}}>
        <div className="af-eyebrow">路段级结冰监测与核查</div>
        <Interactive.H1 name="产品名称">路观冰哨</Interactive.H1>
        <div className="af-agent-name">Agent</div>
        <div className="af-brand-line"/>
        <div className="af-brand-subtitle">一条冻雨预警之后</div>
      </div>
    </>
  );
}

function Desk({label, title, visual, overlay, children}) {
  return (
    <div className="af-desk">
      <header><div className="af-eyebrow">{label}</div><h2>{title}</h2></header>
      <div className="af-desk-grid">
        <div className="af-visual">{visual}</div>
        {children}
      </div>
      {overlay}
    </div>
  );
}

function Evidence({wet = false, temperature = false, checked = false}) {
  return (
    <div className="af-evidence">
      <div className={'af-slot ' + (wet ? 'ready' : '')}>
        <div><span>摄像头 · 干湿</span><strong>{wet ? '桥面湿润' : '待补观测'}</strong></div>
        {wet && <div className="af-slot-photo"><Photo asset="camera" position="center 67%"/></div>}
      </div>
      <div className={'af-slot ' + (temperature ? 'ready' : '')}>
        <div><span>车载 · 实测路温</span><strong className={temperature ? 'af-temperature' : ''}>{temperature ? '−1.0°C' : '待补实测'}</strong></div>
        {temperature && <b>{checked ? '有效' : '待校验'}</b>}
      </div>
    </div>
  );
}

function CaseFile({title = '桥南', status, done = false, children}) {
  return (
    <article className="af-case">
      <div className="af-case-overline">桥南路段</div>
      <div className="af-case-head">
        <h3>{title}</h3>
        <strong className={'af-status ' + (done ? 'done' : '')}>{status}</strong>
      </div>
      {children}
    </article>
  );
}

function Transfer({time, start, end, from, to, asset, children}) {
  if (time < start || time >= end) return null;
  const at = enter(time, start, end);
  return (
    <div className={'af-transfer ' + (asset ? 'photo' : '')} style={{
      left: from[0] + (to[0] - from[0]) * at,
      top: from[1] + (to[1] - from[1]) * at,
      scale: enter(time, start, end, asset ? 1.8 : 1.24, 1),
      opacity: enter(time, start, start + .12) * (1 - enter(time, end - .11, end)),
    }}>
      {asset ? <Photo asset={asset} position="center 67%"/> : children}
    </div>
  );
}

function Forecast() {
  const t = useTime();
  return (
    <Desk label="路观冰哨 Agent" title="未来半小时，桥南路温趋近冻结" visual={
      <>
        <div className="af-map-shadow" style={{opacity: enter(t, .5, 2.3, .28, .09)}}><Corridor/></div>
        <div className="af-forecast">
          <div className="af-visual-heading">30 分钟路温趋势 <span>预测示意</span></div>
          <svg viewBox="0 0 900 430" className="af-chart" aria-label="路温预测线向冻结条件靠近">
            <path d="M70 54V350H837 M70 130H837 M70 202H837" stroke="#5a7479" strokeWidth="1.5" fill="none" opacity=".55"/>
            <path d="M70 303H837" stroke={amber} strokeWidth="2.6" strokeDasharray="6 10" fill="none"/>
            <text x="829" y="334" textAnchor="end" fill={amber} fontSize="26">接近冻结条件</text>
            <defs><clipPath id="af-chart-draw"><rect width={enter(t, 1, 6.1, 71, 900)} height="400"/></clipPath></defs>
            <g clipPath="url(#af-chart-draw)">
              <path d="M70 95 C199 105 217 169 331 187 S516 220 607 248 S736 278 837 292"
                fill="none" stroke={teal} strokeWidth="7" strokeDasharray="13 11" strokeLinecap="round"/>
              <circle cx="70" cy="95" r="9" fill={teal}/>
              <circle cx="837" cy="292" r="9" fill={teal}/>
            </g>
            <g fill="#c0d1ce" fontSize="29"><text x="70" y="398">现在</text><text x="837" y="398" textAnchor="end">＋30 分钟</text></g>
          </svg>
        </div>
      </>
    }>
      <CaseFile status="待核">
        <Evidence/>
        <div className="af-case-foot">需要补齐两项现场观测</div>
      </CaseFile>
    </Desk>
  );
}

function Camera() {
  const t = useTime();
  return (
    <Desk label="按需补测" title="先查桥面干湿"
      overlay={<Transfer time={t} start={2.84} end={3.48} from={[547, 496]} to={[1530, 351]} asset="camera"/>}
      visual={
      <>
        <Photo asset="camera" position="center 61%" scale={1.035 + t * .005}/>
        <div className="af-visual-tag">桥头已有摄像头 · 示意</div>
        <span className="af-camera-box" style={{opacity: enter(t, 1.5, 2.84)}}/>
        <i className="af-camera-result" style={{opacity: enter(t, 2.75, 3.06)}}>湿润区域</i>
      </>
    }>
      <CaseFile status="待核">
        <Evidence wet={t >= 3.45}/>
        <div className="af-case-foot">{t >= 3.45 ? '下一步 · 补实测路温' : '正在获取桥面干湿'}</div>
      </CaseFile>
    </Desk>
  );
}

function Bus() {
  const t = useTime();
  return (
    <Desk label="按需补测" title="让途经公交补一条路温"
      overlay={<Transfer time={t} start={5.87} end={6.48} from={[552, 594]} to={[1110, 542]}>−1.0°C</Transfer>}
      visual={
      <>
        <Corridor t={t} bus/>
        <div className="af-visual-tag">{t < 3 ? '采样请求已发出' : '公交沿原线路行驶'}</div>
        <div className="af-bus-inset" style={{opacity: 1 - enter(t, 2.75, 3.4)}}>
          <Photo asset="bus" position="60% center"/>
        </div>
      </>
    }>
      <CaseFile status="待核">
        <Evidence wet temperature={t >= 6.42}/>
        <div className="af-case-foot">{t >= 6.42 ? '路温已接收 · 等待校验' : '等待车辆通过桥南测点'}</div>
      </CaseFile>
    </Desk>
  );
}

function Verify() {
  const t = useTime();
  const checks = ['路段匹配', '方向一致', '时间有效', '报文质量'];
  return (
    <Desk label="证据校验" title="观测先匹配，再进入核查排序" visual={
      <div className="af-checks">
        <div className="af-visual-heading">桥南采样报文</div>
        {checks.map((label, index) => {
          const pass = t >= 0.55 + index * 0.84;
          return <div className={pass ? 'pass' : ''} key={label}><span>{pass ? '✓' : '·'}</span>{label}</div>;
        })}
      </div>
    }>
      <CaseFile status={t >= 4 ? '校验通过' : '正在校验'} done={t >= 4}>
        <Evidence wet temperature checked={t >= 4}/>
        <div className="af-case-foot">两个观测指向同一段桥面</div>
      </CaseFile>
    </Desk>
  );
}

function Ranking() {
  const t = useTime();
  const progress = enter(t, .45, 1.17);
  const crossingOffset = Math.sin(progress * Math.PI);
  return (
    <Desk label="核查排序" title="桥南优先核查" visual={
      <div className="af-rank">
        <div className="af-visual-heading">核查队列</div>
        <div className="af-rank-stack">
          <div className="af-rank-row" style={{translate: 24 * crossingOffset + 'px ' + 166 * progress + 'px',
            opacity: 1 - .55 * crossingOffset}}>
            <div><strong>背阴匝道</strong><small>只有车辆经过记录</small></div><span>待核</span>
          </div>
          <div className="af-rank-row af-priority-row" style={{
            translate: -10 * crossingOffset + 'px ' + 166 * (1 - progress) + 'px',
          }}>
            <div><strong>桥南</strong><small>同一路段 · 湿润＋低路温</small></div><span>{t >= .65 ? '优先核查 ↑' : '待排序'}</span>
          </div>
        </div>
      </div>
    }>
      <CaseFile status="依据已齐" done>
        <Evidence wet temperature checked/>
        <div className="af-case-foot">生成核查工单草稿</div>
      </CaseFile>
    </Desk>
  );
}

function Order({review = false}) {
  const t = useTime();
  const approved = review && t >= 1.84;
  return (
    <Desk label="人工派工" title={approved ? '值班员已确认派工' : '建议和依据一起交给值班员'}
      visual={<><Corridor t={t} approved={approved}/><div className="af-visual-tag">{approved ? '核查车前往 · 桥南' : '核查位置 · 桥南'}</div></>}>
      <CaseFile title="核查工单" status={approved ? '已派工' : '草稿'} done={approved}>
        <Evidence wet temperature checked/>
        <div className={'af-order-action ' + (approved ? 'confirmed' : '')}>
          <span>{approved ? '✓ 值班员已确认' : review ? '确认派工' : '等待值班员确认'}</span>
          {review && t >= .72 && !approved && (
            <i className="af-click" style={{
              scale: enter(t, .72, 1.62, 1.35, .72),
              opacity: enter(t, .72, 1.2),
            }}/>
          )}
        </div>
      </CaseFile>
    </Desk>
  );
}

function Field({returned = false}) {
  const t = useTime();
  return (
    <Desk label="现场核查" title={returned ? '现场结果已归入原工单' : '现场核查桥面状态'} visual={
      <>
        <Photo asset="field" position="55% center" scale={1.035 + t * .005}/>
        <div className="af-visual-tag">现场画面 · 情景示意</div>
        {returned && (
          <div className="af-field-result" style={{opacity: enter(t, .04, .55)}}>
            <span>回填结果</span><strong>发现薄冰</strong>
          </div>
        )}
      </>
    }>
      <CaseFile title="核查工单" status={returned ? '已核查' : '待现场回填'} done={returned}>
        <Evidence wet temperature checked/>
        {returned ? (
          <div className="af-case-foot af-receipt">
            <div className="af-receipt-img"><Photo asset="field" position="70% 62%"/></div>
            <div><span>现场回执</span><strong>发现薄冰</strong></div>
          </div>
        ) : <div className="af-case-foot">核查位置 · 桥南</div>}
      </CaseFile>
    </Desk>
  );
}

function Closing() {
  const t = useTime();
  return (
    <>
      <div className="af-opening-map af-close-map" style={{scale: enter(t, 0, 5, 1.065, 1)}}>
        <Corridor finished/>
      </div>
      <div className="af-opening af-close">
        <div className="af-eyebrow">路观冰哨 Agent</div>
        <Interactive.H1 name="片尾致谢">感谢聆听</Interactive.H1>
        <div className="af-brand-line"/>
        <div className="af-brand-subtitle">长春首条走廊处于试点方案阶段</div>
      </div>
    </>
  );
}

function Subtitles() {
  const ms = useTime() * 1000;
  const line = captions.find(({startMs, endMs}) => ms >= startMs && ms < endMs);
  return line && <div className="af-subtitle"><span>{line.text}</span></div>;
}

export function AgentFilm() {
  const {fps} = useVideoConfig();
  return (
    <AbsoluteFill className="agent-film">
      <Track name="画面与动作">
        <Sequence name="区域预警和固定站" from={0} durationInFrames={10 * fps}><Coverage/></Sequence>
        <Sequence name="反光路面与核查缺口" from={10 * fps} durationInFrames={12 * fps}><Comparison/></Sequence>
        <Sequence name="路观冰哨 Agent" from={22 * fps} durationInFrames={7 * fps}><Product/></Sequence>
        <Sequence name="桥南路温预测" from={29 * fps} durationInFrames={10 * fps}><Forecast/></Sequence>
        <Sequence name="既有摄像头" from={39 * fps} durationInFrames={6 * fps}><Camera/></Sequence>
        <Sequence name="途经公交补测" from={45 * fps} durationInFrames={8 * fps}><Bus/></Sequence>
        <Sequence name="报文质量校验" from={53 * fps} durationInFrames={Math.round(4.7 * fps)}><Verify/></Sequence>
        <Sequence name="桥南升至核查队首" from={Math.round(57.7 * fps)} durationInFrames={Math.round(6.3 * fps)}><Ranking/></Sequence>
        <Sequence name="核查工单草稿" from={64 * fps} durationInFrames={6 * fps}><Order/></Sequence>
        <Sequence name="值班员确认派工" from={70 * fps} durationInFrames={5 * fps}><Order review/></Sequence>
        <Sequence name="桥面现场核查" from={75 * fps} durationInFrames={Math.round(4.3 * fps)}><Field/></Sequence>
        <Sequence name="回填原工单" from={Math.round(79.3 * fps)} durationInFrames={Math.round(3.7 * fps)}><Field returned/></Sequence>
        <Sequence name="回到走廊与片尾致谢" from={83 * fps} durationInFrames={7 * fps}><Closing/></Sequence>
      </Track>
      <div className="af-disclosure">模拟场景演示</div>
      <Sequence name="中文配音字幕"><Subtitles/></Sequence>
      <Audio name="旁白、配乐与音效" src={staticFile('agent-mix.wav')}/>
    </AbsoluteFill>
  );
}
