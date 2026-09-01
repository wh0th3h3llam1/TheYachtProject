// anime.js v4 (named exports). All motion goes through here so prefers-reduced-motion is honoured in one place.
import { animate, stagger } from "animejs";

export function reducedMotion() {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

/**
 * One app-wide flasher drives `--flash` on <html>, so every unacknowledged alarm
 * flashes in sync (as on bridge alert panels). Returns a stop function.
 */
export function startAlarmFlasher() {
  const root = document.documentElement;
  if (reducedMotion()) {
    root.style.setProperty("--flash", "1");
    return () => {};
  }
  const state = { v: 1 };
  const anim = animate(state, {
    v: [1, 0.22],
    duration: 560,
    ease: "inOutSine",
    loop: true,
    alternate: true,
    onUpdate: () => root.style.setProperty("--flash", state.v.toFixed(3))
  });
  return () => {
    anim.pause();
    root.style.setProperty("--flash", "1");
  };
}

/** Tween a number and hand each frame to `onFrame`. Returns the animation (or null). */
export function tweenValue(from, to, onFrame, duration = 700, ease = "outQuad") {
  if (reducedMotion() || from === to) {
    onFrame(to);
    return null;
  }
  const state = { v: from };
  return animate(state, { v: to, duration, ease, onUpdate: () => onFrame(state.v) });
}

/** Staggered entrance for newly arrived rows. */
export function enterStagger(elements) {
  const list = Array.from(elements || []);
  if (!list.length) return;
  if (reducedMotion()) {
    list.forEach((el) => (el.style.opacity = "1"));
    return;
  }
  list.forEach((el) => (el.style.opacity = "0"));
  animate(list, {
    opacity: [0, 1],
    translateX: [-16, 0],
    duration: 460,
    delay: stagger(70),
    ease: "outCubic"
  });
}

/** Stroke-draw SVG paths left to right with a stagger. */
export function drawPaths(paths) {
  const list = Array.from(paths || []);
  list.forEach((path, i) => {
    let len = 0;
    try {
      len = path.getTotalLength();
    } catch {
      len = 0;
    }
    if (!len || reducedMotion()) {
      path.style.strokeDasharray = "";
      path.style.strokeDashoffset = "";
      return;
    }
    path.style.strokeDasharray = `${len}`;
    path.style.strokeDashoffset = `${len}`;
    const state = { v: len };
    animate(state, {
      v: 0,
      duration: 1300,
      delay: i * 110,
      ease: "inOutQuad",
      onUpdate: () => (path.style.strokeDashoffset = `${state.v}`),
      onComplete: () => {
        path.style.strokeDasharray = "";
        path.style.strokeDashoffset = "";
      }
    });
  });
}
