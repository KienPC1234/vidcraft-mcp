import React from 'react';
import {Composition, registerRoot} from 'remotion';
import {ExplainerComposition, explainerDefaults} from './Composition';

const Root: React.FC = () => (
  <Composition
    id="Explainer"
    component={ExplainerComposition}
    durationInFrames={180}
    fps={30.0}
    width={1920}
    height={1080}
    defaultProps={explainerDefaults}
  />
);

registerRoot(Root);
