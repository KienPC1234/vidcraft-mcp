import React from 'react';
import {Composition, registerRoot} from 'remotion';
import {VietnameseShortComposition, vietnameseShortDefaults} from './Composition';

const Root: React.FC = () => (
  <Composition
    id="VietnameseShort"
    component={VietnameseShortComposition}
    durationInFrames={150}
    fps={30.0}
    width={1080}
    height={1920}
    defaultProps={vietnameseShortDefaults}
  />
);

registerRoot(Root);
