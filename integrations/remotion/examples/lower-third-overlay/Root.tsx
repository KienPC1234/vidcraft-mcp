import React from 'react';
import {Composition, registerRoot} from 'remotion';
import {LowerThirdOverlayComposition, lowerThirdOverlayDefaults} from './Composition';

const Root: React.FC = () => (
  <Composition
    id="LowerThirdOverlay"
    component={LowerThirdOverlayComposition}
    durationInFrames={120}
    fps={30.0}
    width={1920}
    height={1080}
    defaultProps={lowerThirdOverlayDefaults}
  />
);

registerRoot(Root);
