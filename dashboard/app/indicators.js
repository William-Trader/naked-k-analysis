function ema(values, period) {
  let current = null;
  return values.map((value, i) => {
    if (i < period - 1) return null;
    current = current === null
      ? values.slice(0, period).reduce((sum, v) => sum + v, 0) / period
      : current + (value - current) * 2 / (period + 1);
    return current;
  });
}

function wilder(current, value, i, period = 14) {
  return i <= period ? current + value / period : current + (value - current) / period;
}

export function indicators(bars, kind) {
  if (kind === 'macd') {
    const closes = bars.map(bar => bar.c);
    const fast = ema(closes, 12), slow = ema(closes, 26);
    const line = slow.slice(25).map((value, i) => fast[i + 25] - value);
    const signal = ema(line, 9);
    return [{ name: 'MACD', values: [...Array(25).fill(null), ...line] },
      { name: '信号线', values: [...Array(25).fill(null), ...signal] },
      { name: '柱', type: 'histogram', values: [...Array(25).fill(null),
        ...signal.map((value, i) => value === null ? null : line[i] - value)] }];
  }
  let gains = 0, losses = 0, ranges = 0;
  const values = bars.map((bar, i) => {
    if (i === 0) return null;
    const prev = bars[i - 1];
    const move = bar.c - prev.c;
    gains = wilder(gains, Math.max(move, 0), i);
    losses = wilder(losses, Math.max(-move, 0), i);
    ranges = wilder(ranges, Math.max(bar.h - bar.l, Math.abs(bar.h - prev.c), Math.abs(bar.l - prev.c)), i);
    if (i < 14) return null;
    if (kind === 'atr') return 100 * ranges / bar.c;
    if (!losses) return gains ? 100 : 50;
    return 100 - 100 / (1 + gains / losses);
  });
  return [{ name: kind === 'atr' ? 'ATR % · 14' : 'RSI · 14', values }];
}

export function atTime(bars, seconds, span = 1) {
  let low = 0, high = bars.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (bars[mid].t <= seconds * 1000) low = mid + 1;
    else high = mid;
  }
  const bar = bars[low - 1];
  return bar && seconds * 1000 < bar.t + span * 1000 ? bar : null;
}
