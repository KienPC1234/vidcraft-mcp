import React, {useEffect, useMemo, useRef, useState} from 'react';
import {Player, type PlayerRef} from '@remotion/player';

export type PreviewPropertySchema = {
  type?: string;
  enum?: string[];
  minimum?: number;
  maximum?: number;
  pattern?: string;
  description?: string;
};

export type PreviewConfig = {
  compositionId: string;
  componentName: string;
  width: number;
  height: number;
  fps: number;
  durationInFrames: number;
  initialProps: Record<string, unknown>;
  propsSchema?: {
    properties?: Record<string, PreviewPropertySchema>;
    required?: string[];
  };
};

type PreviewAppProps = {
  Component: React.ComponentType<any>;
  config: PreviewConfig;
};

const isColorProperty = (key: string, schema: PreviewPropertySchema): boolean =>
  key.toLowerCase().includes('color') || /#\[0-9a-f\]|#\[0-9a-fA-F\]/i.test(schema.pattern || '');

const JsonControl: React.FC<{
  id: string;
  label: string;
  value: unknown;
  onChange: (value: unknown) => void;
}> = ({id, label, value, onChange}) => {
  const [draft, setDraft] = useState(() => JSON.stringify(value ?? null, null, 2));
  const [error, setError] = useState('');
  useEffect(() => {
    setDraft(JSON.stringify(value ?? null, null, 2));
    setError('');
  }, [value]);
  return (
    <label className="field" htmlFor={id}>
      <span>{label} (JSON)</span>
      <textarea
        id={id}
        rows={5}
        value={draft}
        onChange={(e) => {
          setDraft(e.target.value);
          try {
            onChange(JSON.parse(e.target.value));
            setError('');
          } catch (err) {
            setError(err instanceof Error ? err.message : 'Invalid JSON');
          }
        }}
      />
      {error ? <small className="error-text">{error}</small> : null}
    </label>
  );
};

const PropertyControl: React.FC<{
  name: string;
  schema: PreviewPropertySchema;
  value: unknown;
  onChange: (value: unknown) => void;
}> = ({name, schema, value, onChange}) => {
  const label = name.replace(/([A-Z])/g, ' $1').replace(/^./, (c) => c.toUpperCase());
  const id = `prop-${name}`;

  if (Array.isArray(schema.enum) && schema.enum.length > 0) {
    return (
      <label className="field" htmlFor={id}>
        <span>{label}</span>
        <select id={id} value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>
          {schema.enum.map((option) => (
            <option key={option} value={option}>{option}</option>
          ))}
        </select>
      </label>
    );
  }
  if (schema.type === 'boolean') {
    return (
      <label className="field field-check" htmlFor={id}>
        <span>{label}</span>
        <input id={id} type="checkbox" checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} />
      </label>
    );
  }
  if (schema.type === 'number' || schema.type === 'integer') {
    return (
      <label className="field" htmlFor={id}>
        <span>{label}</span>
        <input
          id={id}
          type="number"
          step={schema.type === 'integer' ? 1 : 'any'}
          value={Number(value ?? 0)}
          onChange={(e) => onChange(Number(e.target.value))}
        />
      </label>
    );
  }
  if (schema.type === 'string' && isColorProperty(name, schema)) {
    const color = typeof value === 'string' && /^#[0-9a-fA-F]{6}$/.test(value) ? value : '#ffffff';
    return (
      <label className="field" htmlFor={id}>
        <span>{label}</span>
        <div className="color-row">
          <input id={id} type="color" value={color} onChange={(e) => onChange(e.target.value)} />
          <input
            aria-label={`${label} hex value`}
            type="text"
            value={String(value ?? '')}
            onChange={(e) => onChange(e.target.value)}
          />
        </div>
      </label>
    );
  }
  if (schema.type === 'string') {
    const text = String(value ?? '');
    const long = text.length > 64 || name.toLowerCase().includes('subtitle') || name.toLowerCase().includes('text');
    return (
      <label className="field" htmlFor={id}>
        <span>{label}</span>
        {long ? (
          <textarea id={id} rows={3} value={text} onChange={(e) => onChange(e.target.value)} />
        ) : (
          <input id={id} type="text" value={text} onChange={(e) => onChange(e.target.value)} />
        )}
      </label>
    );
  }
  // Arrays / objects are edited as JSON so arbitrary caption word timings and
  // data series remain editable without a bespoke form for every component.
  return <JsonControl id={id} label={label} value={value} onChange={onChange} />;
};

export const PreviewApp: React.FC<PreviewAppProps> = ({Component, config}) => {
  const [props, setProps] = useState<Record<string, unknown>>(config.initialProps);
  const [frame, setFrame] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [scale, setScale] = useState(0.5);
  const [error, setError] = useState('');
  const playerRef = useRef<PlayerRef>(null);
  const properties = config.propsSchema?.properties ?? {};
  const propertyNames = useMemo(() => {
    const keys = Object.keys(properties);
    return keys.length > 0 ? keys : Object.keys(config.initialProps);
  }, [properties, config.initialProps]);

  useEffect(() => {
    const player = playerRef.current;
    if (!player) return;
    const onFrame = (event: {detail: {frame: number}}) => setFrame(event.detail.frame);
    const onPlay = () => setPlaying(true);
    const onPause = () => setPlaying(false);
    const onError = (event: {detail: {error: Error}}) => setError(event.detail.error?.message || 'Preview error');
    player.addEventListener('frameupdate', onFrame);
    player.addEventListener('play', onPlay);
    player.addEventListener('pause', onPause);
    player.addEventListener('error', onError);
    return () => {
      player.removeEventListener('frameupdate', onFrame);
      player.removeEventListener('play', onPlay);
      player.removeEventListener('pause', onPause);
      player.removeEventListener('error', onError);
    };
  }, []);

  const update = (name: string, value: unknown) => {
    setProps((previous) => ({...previous, [name]: value}));
  };
  const seek = (next: number) => {
    const clamped = Math.max(0, Math.min(config.durationInFrames - 1, Math.round(next)));
    playerRef.current?.seekTo(clamped);
    setFrame(clamped);
  };
  const displayWidth = Math.round(config.width * scale);
  const displayHeight = Math.round(config.height * scale);
  const safeFps = Number.isFinite(config.fps) && config.fps > 0 ? config.fps : 30;
  const currentSeconds = (frame / safeFps).toFixed(2);
  const totalSeconds = (config.durationInFrames / safeFps).toFixed(2);

  return (
    <div className="app">
      <header className="topbar">
        <div>
          <div className="brand">VIDCRAFT · REMOTION PLAYER</div>
          <h1>{config.compositionId}</h1>
          <p className="meta">
            {config.width}×{config.height} · {safeFps} fps · {config.durationInFrames} frames · component {config.componentName}
          </p>
        </div>
        <div className="license">Remotion Player prototype · check your Remotion license eligibility</div>
      </header>
      <main className="layout">
        <section className="stage-wrap">
          <div className="stage" style={{width: displayWidth, height: displayHeight}}>
            {error ? <div className="stage-error">{error}</div> : null}
            <Player
              ref={playerRef}
              component={Component}
              inputProps={props}
              durationInFrames={config.durationInFrames}
              fps={safeFps}
              compositionWidth={config.width}
              compositionHeight={config.height}
              controls={false}
              loop
              logLevel="error"
              style={{width: displayWidth, height: displayHeight}}
            />
          </div>
          <div className="transport">
            <button type="button" onClick={() => playerRef.current?.toggle()} aria-label={playing ? 'Pause' : 'Play'}>
              {playing ? 'Pause' : 'Play'}
            </button>
            <button type="button" onClick={() => { playerRef.current?.pause(); seek(0); }}>Restart</button>
            <input
              aria-label="Seek frame"
              type="range"
              min={0}
              max={Math.max(0, config.durationInFrames - 1)}
              value={frame}
              onChange={(e) => seek(Number(e.target.value))}
            />
            <span className="time">{frame} / {Math.max(0, config.durationInFrames - 1)} · {currentSeconds}s / {totalSeconds}s</span>
            <label className="scale">
              Preview
              <select value={scale} onChange={(e) => setScale(Number(e.target.value))}>
                <option value={0.25}>25%</option>
                <option value={0.5}>50%</option>
                <option value={0.75}>75%</option>
                <option value={1}>100%</option>
              </select>
            </label>
          </div>
        </section>
        <aside className="panel">
          <h2>Editable props</h2>
          <p className="hint">Changes update the Player immediately; no video export or bundle rebuild is needed.</p>
          {propertyNames.length === 0 ? <p>This composition has no editable properties.</p> : null}
          {propertyNames.map((name) => (
            <PropertyControl
              key={name}
              name={name}
              schema={properties[name] ?? {type: Array.isArray(props[name]) ? 'array' : typeof props[name] === 'number' ? 'number' : typeof props[name] === 'boolean' ? 'boolean' : typeof props[name] === 'object' ? 'object' : 'string'}}
              value={props[name]}
              onChange={(value) => update(name, value)}
            />
          ))}
          <details>
            <summary>Current props JSON</summary>
            <pre>{JSON.stringify(props, null, 2)}</pre>
          </details>
        </aside>
      </main>
    </div>
  );
};
