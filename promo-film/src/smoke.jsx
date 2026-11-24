import React from 'react';
import {AbsoluteFill, Composition, registerRoot, staticFile} from 'remotion';
import {Audio} from '@remotion/media';

const Smoke = () => (
  <AbsoluteFill style={{
    background: 'linear-gradient(150deg, #101820, #28414c)',
    color: '#eff8fa', alignItems: 'center', justifyContent: 'center',
    fontFamily: 'Microsoft YaHei, sans-serif', fontSize: 64,
  }}>
    这趟先去桥南。
    <Audio src={staticFile('smoke.wav')} />
  </AbsoluteFill>
);

registerRoot(() => <Composition id="Smoke" component={Smoke} width={1920} height={1080} fps={30} durationInFrames={150} />);
