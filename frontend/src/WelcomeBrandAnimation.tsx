import { type AnimationEvent, type CSSProperties, useEffect, useState } from 'react';
import { WelcomeBrandScene } from './WelcomeBrandScene';
import './welcome-brand-animation.css';

const DURATION_MS = 13_200; // The supplied scene uses a single 13.2-second CSS clock.
const REDUCED_MOTION = '(prefers-reduced-motion: reduce)';

export type WelcomePlayback = { sequence: number; startedAt: number | null; finished: boolean };

type Props = {
  run: WelcomePlayback;
  onStart: (sequence: number, startedAt: number) => void;
  onFinish: (sequence: number) => void;
};

export function WelcomeBrandAnimation({run, onStart, onFinish}: Props) {
  // Sample once per mount, not on rerenders (editing the prompt, model, or language).
  const [elapsed] = useState(() => run.startedAt === null ? 0 : Math.max(0, performance.now() - run.startedAt));
  const [reducedInitially] = useState(() => window.matchMedia(REDUCED_MOTION).matches);
  const staticFrame = run.finished || reducedInitially || elapsed >= DURATION_MS;
  const style = !staticFrame && elapsed > 0 ? {'--opa-delay': `${-elapsed}ms`} as CSSProperties : undefined;
  const sequence = run.sequence;

  useEffect(() => {
    const media = window.matchMedia(REDUCED_MOTION);
    const settleIfReduced = () => { if (media.matches) onFinish(sequence); };
    settleIfReduced();
    media.addEventListener('change', settleIfReduced);
    return () => media.removeEventListener('change', settleIfReduced);
  }, [onFinish, sequence]);

  // All parts share the same clock; only the convoy's event controls lifecycle.
  const isClockEvent = (event: AnimationEvent<HTMLDivElement>) =>
    event.animationName === 'opa-convoy' && event.target instanceof Element &&
    event.target.classList.contains('opa__convoy');

  return <div className="oceanpilot-animation" data-mode={staticFrame ? 'static' : 'once'} style={style}
    aria-hidden="true"
    onAnimationStart={event => {
      if (isClockEvent(event)) onStart(sequence, performance.now() - event.elapsedTime * 1000);
    }}
    onAnimationEnd={event => { if (isClockEvent(event)) onFinish(sequence); }}>
    <WelcomeBrandScene/>
  </div>;
}
