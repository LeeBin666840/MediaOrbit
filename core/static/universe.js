/* =========================================================
   星空 + 流星背景画布
   轻量实现：闪烁星点 + 偶发流星，DPR 自适应，resize 重建
   ========================================================= */
(function () {
  const canvas = document.getElementById('universe');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');

  let W = 0, H = 0, stars = [], meteors = [];
  const STAR_COUNT = 140;          // 星点密度（按 1080p 估算，随面积缩放）
  const METEOR_INTERVAL = [3500, 9000]; // 流星间隔随机范围(ms)
  let meteorTimer = null;

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    W = window.innerWidth;
    H = window.innerHeight;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    buildStars();
  }

  function buildStars() {
    const count = Math.round(STAR_COUNT * (W * H) / (1920 * 1080));
    stars = Array.from({ length: count }, () => ({
      x: Math.random() * W,
      y: Math.random() * H,
      r: Math.random() * 1.2 + 0.3,
      baseAlpha: Math.random() * 0.5 + 0.25,
      twinkleSpeed: Math.random() * 1.5 + 0.4,
      phase: Math.random() * Math.PI * 2,
      // 大部分白星，少量暖金星呼应主色
      color: Math.random() < 0.18 ? '255, 214, 110' : '226, 232, 240',
    }));
  }

  function spawnMeteor() {
    const fromLeft = Math.random() < 0.5;
    const speed = Math.random() * 3 + 5;
    const angle = (Math.random() * 10 + 30) * Math.PI / 180; // 30°~40° 下坠
    meteors.push({
      x: fromLeft ? Math.random() * W * 0.4 : Math.random() * W * 0.4 + W * 0.6,
      y: -20,
      vx: (fromLeft ? 1 : -1) * Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed,
      life: 1,
      decay: Math.random() * 0.008 + 0.006,
    });
    scheduleMeteor();
  }

  function scheduleMeteor() {
    const [min, max] = METEOR_INTERVAL;
    meteorTimer = setTimeout(spawnMeteor, Math.random() * (max - min) + min);
  }

  let last = 0;
  function frame(ts) {
    const dt = Math.min((ts - last) / 1000 || 0, 0.05);
    last = ts;
    ctx.clearRect(0, 0, W, H);

    // 星点（相位闪烁）
    for (const s of stars) {
      const a = s.baseAlpha * (0.6 + 0.4 * Math.sin(ts / 1000 * s.twinkleSpeed + s.phase));
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(${s.color}, ${a.toFixed(3)})`;
      ctx.fill();
    }

    // 流星（渐隐尾迹）
    for (let i = meteors.length - 1; i >= 0; i--) {
      const m = meteors[i];
      m.x += m.vx;
      m.y += m.vy;
      m.life -= m.decay;
      if (m.life <= 0 || m.y > H + 40 || m.x < -40 || m.x > W + 40) {
        meteors.splice(i, 1);
        continue;
      }
      const tailX = m.x - m.vx * 14;
      const tailY = m.y - m.vy * 14;
      const grad = ctx.createLinearGradient(m.x, m.y, tailX, tailY);
      grad.addColorStop(0, `rgba(255, 230, 160, ${(0.9 * m.life).toFixed(3)})`);
      grad.addColorStop(1, 'rgba(255, 230, 160, 0)');
      ctx.strokeStyle = grad;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(m.x, m.y);
      ctx.lineTo(tailX, tailY);
      ctx.stroke();
    }

    requestAnimationFrame(frame);
  }

  window.addEventListener('resize', resize);
  document.addEventListener('visibilitychange', () => {
    // 页面隐藏时暂停流星计时，避免回到前台时堆积
    if (document.hidden) clearTimeout(meteorTimer);
    else scheduleMeteor();
  });

  resize();
  scheduleMeteor();
  requestAnimationFrame(frame);
})();
