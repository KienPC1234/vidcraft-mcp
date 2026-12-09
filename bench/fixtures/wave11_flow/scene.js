(() => {
  const canvas = document.getElementById("chart");
  const ctx = canvas.getContext("2d");
  const text = (id, value) => { document.getElementById(id).textContent = value; };
  const colors = { ink: "#234953", pale: "#c5d6cc", land: "#9aaa8a", water: "#47818a" };
  const slopes = [[.05,.63],[.26,.30],[.38,.56],[.53,.24],[.69,.68],[.79,.40],[.98,.63]];
  const profiles = [
    { title: "Rain lands", caption: "A rainfall pulse crosses the basin.", values: [2,4,9,14,11,6,3,1], unit: " mm/h" },
    { title: "Water gathers", caption: "Small channels feed a wider stream.", values: [1,2,2,4,5,7,8,9], unit: " m³/s" },
    { title: "The river responds", caption: "Discharge peaks as the rain eases.", values: [1,2,3,6,9,12,10,8], unit: " m³/s" },
  ];

  function contour(ctx, level, width, height) {
    ctx.beginPath();
    for (let i = 0; i <= 40; i++) {
      const u = i / 40;
      const x = u * width;
      const y = height * (.44 + level * .047 + .07 * Math.sin(u * 9 + level * .24));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  function landscape(width, height, scene, fraction) {
    ctx.fillStyle = colors.pale;
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = "#e3e9dc";
    for (let level = -6; level <= 9; level++) contour(ctx, level, width, height);
    ctx.beginPath();
    ctx.moveTo(0, height * .76);
    for (const [x,y] of slopes) ctx.lineTo(x * width, y * height);
    ctx.lineTo(width, height * .74);
    ctx.lineTo(width, height);
    ctx.lineTo(0, height);
    ctx.closePath();
    ctx.fillStyle = colors.land;
    ctx.fill();

    if (scene === 0) {
      ctx.strokeStyle = colors.water;
      ctx.lineWidth = Math.max(1, width / 160);
      for (let i = 0; i < 26; i++) {
        const x = ((i * 31 % 101) / 101) * width;
        const y = ((i * 53 / 100 + fraction * 4) % 1) * height * .56;
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x - width * .018, y + height * .055); ctx.stroke();
      }
    } else {
      ctx.strokeStyle = colors.water;
      ctx.lineCap = "round";
      ctx.lineWidth = width * (.018 + scene * .012 + fraction * .02);
      ctx.beginPath();
      ctx.moveTo(width * .52, height * .33);
      ctx.bezierCurveTo(width * .64, height * .68, width * .36, height * .72, width * .59, height * .91);
      ctx.stroke();
      ctx.strokeStyle = "#d9ece0";
      ctx.lineWidth *= .26;
      ctx.stroke();
    }
  }

  function graph({ width, height, values, portion, accent }) {
    const max = Math.max(...values, 1);
    const barWidth = width / values.length;
    for (const [index, value] of values.entries()) {
      const reveal = Math.max(.06, Math.min(1, portion * values.length - index));
      const barHeight = (value / max) * height * reveal;
      ctx.fillStyle = index <= Math.floor(portion * (values.length - 1)) ? accent : "#9ca9a0";
      ctx.fillRect(index * barWidth, height - barHeight, barWidth * .69, barHeight);
    }
  }

  window.VidCraft = {
    seek(frame) {
      const { scene = 0, title, accent = colors.ink, scale = 1 } = window.__VCM_PROPS__ || {};
      const profile = profiles[scene] || profiles[0];
      const values = profile.values.map(value => value * scale);
      const fraction = Math.max(0, Math.min(1, frame / 359));
      const current = Math.floor(fraction * (values.length - 1));
      text("title", title || profile.title);
      text("description", profile.caption);
      text("value", values[current].toFixed(1) + profile.unit);
      document.getElementById("value").style.color = accent;
      document.getElementById("progress").setAttribute("stroke-dasharray", (100 * fraction) + " 100");
      canvas.width = window.__VCM_CONTEXT__.width;
      canvas.height = window.__VCM_CONTEXT__.height;
      const w = canvas.width, h = canvas.height;
      ctx.save();
      ctx.translate(w * .45, h * .10);
      landscape(w * .50, h * .54, scene, fraction);
      ctx.restore();
      ctx.save();
      ctx.translate(w * .46, h * .68);
      graph({width: w * .49, height: h * .19, values, portion: fraction, accent});
      ctx.restore();
    },
  };
})();
