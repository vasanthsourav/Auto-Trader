// Confetti — tiny zero-dependency canvas confetti for target-hit
// celebrations. One module-level full-screen canvas; multiple bursts
// queue particles into the shared system so back-to-back hits don't
// fight each other.
//
// Usage: import { fireConfetti } from './Confetti'; fireConfetti();
//
// Particles are simple coloured rectangles with rotation + gravity.
// No dependency on canvas-confetti or react-confetti.

let canvas: HTMLCanvasElement | null = null;
let ctx: CanvasRenderingContext2D | null = null;
let particles: Particle[] = [];
let rafId: number | null = null;

interface Particle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  rot: number;
  vrot: number;
  size: number;
  color: string;
  shape: 'rect' | 'circle';
  ttl: number;     // frames remaining
  maxTtl: number;
}

// Trader-friendly palette — green/orange/gold/blue. Avoids hot red so
// we don't crosswire "celebration" with "loss".
const PALETTE = ['#1aa260', '#e35b2d', '#ffb800', '#3b82f6', '#a855f7'];

function ensureCanvas() {
  if (canvas) return;
  canvas = document.createElement('canvas');
  canvas.style.cssText = `
    position: fixed; inset: 0; pointer-events: none; z-index: 9999;
  `;
  document.body.appendChild(canvas);
  ctx = canvas.getContext('2d');
  resize();
  window.addEventListener('resize', resize);
}

function resize() {
  if (!canvas) return;
  canvas.width = window.innerWidth * window.devicePixelRatio;
  canvas.height = window.innerHeight * window.devicePixelRatio;
  canvas.style.width = `${window.innerWidth}px`;
  canvas.style.height = `${window.innerHeight}px`;
  ctx?.scale(window.devicePixelRatio, window.devicePixelRatio);
}

function step() {
  if (!ctx || !canvas) {
    rafId = null;
    return;
  }
  const h = window.innerHeight;
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  for (const p of particles) {
    p.vy += 0.18;             // gravity
    p.vx *= 0.995;            // air drag
    p.x += p.vx;
    p.y += p.vy;
    p.rot += p.vrot;
    p.ttl -= 1;

    const fade = Math.max(0, Math.min(1, p.ttl / p.maxTtl));
    ctx.save();
    ctx.translate(p.x, p.y);
    ctx.rotate(p.rot);
    ctx.globalAlpha = fade;
    ctx.fillStyle = p.color;
    if (p.shape === 'rect') {
      ctx.fillRect(-p.size / 2, -p.size / 2, p.size, p.size * 0.6);
    } else {
      ctx.beginPath();
      ctx.arc(0, 0, p.size / 2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  particles = particles.filter(p => p.ttl > 0 && p.y < h + 40);

  if (particles.length > 0) {
    rafId = requestAnimationFrame(step);
  } else {
    rafId = null;
  }
}

/**
 * Fire a confetti burst.
 *
 * @param origin top-of-screen x position in 0..1 (0=left, 1=right).
 *               Defaults to centre — pass a specific value if firing
 *               from a particular tile or DOM element.
 * @param count  number of particles. Default 80.
 */
export function fireConfetti(origin: number = 0.5, count: number = 80): void {
  if (typeof window === 'undefined') return;
  ensureCanvas();
  const startX = origin * window.innerWidth;
  const startY = -10;
  for (let i = 0; i < count; i++) {
    const angle = (Math.random() - 0.5) * Math.PI * 0.6;  // -54° to +54°
    const speed = 6 + Math.random() * 6;
    particles.push({
      x: startX + (Math.random() - 0.5) * 80,
      y: startY,
      vx: Math.sin(angle) * speed * (Math.random() < 0.5 ? -1 : 1) * 0.7,
      vy: Math.cos(angle) * speed * 0.7,
      rot: Math.random() * Math.PI * 2,
      vrot: (Math.random() - 0.5) * 0.3,
      size: 6 + Math.random() * 6,
      color: PALETTE[Math.floor(Math.random() * PALETTE.length)],
      shape: Math.random() < 0.7 ? 'rect' : 'circle',
      ttl: 120 + Math.floor(Math.random() * 60),
      maxTtl: 180,
    });
  }
  if (rafId === null) {
    rafId = requestAnimationFrame(step);
  }
}
