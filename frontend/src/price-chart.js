import { CandlestickSeries, createChart, LineSeries, LineStyle } from 'lightweight-charts';
import { formatPrice, timeIST, toSeconds } from './research.js';

function tickTime(seconds) {
  return timeIST(seconds * 1000);
}

export function mountPriceChart(container) {
  const chart = createChart(container, {
    autoSize: true,
    layout: {
      background: { color: '#171c23' }, textColor: '#aab3bf', attributionLogo: false, fontSize: 11,
    },
    grid: { vertLines: { color: '#212933' }, horzLines: { color: '#212933' } },
    rightPriceScale: { borderColor: '#29313b' },
    localization: { locale: 'en-IN', priceFormatter: formatPrice, timeFormatter: tickTime },
    timeScale: { timeVisible: true, borderColor: '#29313b', tickMarkFormatter: tickTime, fixRightEdge: true },
  });
  const candles = chart.addSeries(CandlestickSeries, {
    upColor: '#75a995', downColor: '#c17b7b', wickUpColor: '#75a995', wickDownColor: '#c17b7b',
    borderVisible: false,
  });
  const trend = chart.addSeries(LineSeries, {
    color: '#a9bbd5', lineWidth: 1, lineStyle: LineStyle.Dashed, crosshairMarkerVisible: false,
    lastValueVisible: false, priceLineVisible: false,
  });
  let levels = [];

  return function draw(bars, overlays) {
    candles.setData(bars.map(({ time, open, high, low, close, closed }) => ({
      time: toSeconds(time), open, high, low, close, ...(closed ? {} : { color: '#8294ad', wickColor: '#8294ad' }),
    })));
    trend.setData((overlays?.trendline ?? []).map(({ time, value }) => ({ time: toSeconds(time), value })));

    for (const level of levels) candles.removePriceLine(level);
    levels = [];
    if (overlays) {
      levels = [
        candles.createPriceLine({ price: overlays.support, color: '#75a995', lineWidth: 1, axisLabelVisible: false }),
        candles.createPriceLine({ price: overlays.resistance, color: '#c17b7b', lineWidth: 1, axisLabelVisible: false }),
      ];
    }
    if (bars.length > 0) chart.timeScale().fitContent();
  };
}
