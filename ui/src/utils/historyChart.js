// 仓库和公招的历史曲线共用坐标轴、提示框和线条样式。日期标签省略年份。
export function historyChartOption({
  xData,
  yData,
  name,
  color,
  isDark,
  tooltipFormatter,
  valueFormatter
}) {
  return {
    animation: true,
    grid: {
      left: 10,
      right: 18,
      top: 24,
      bottom: 40,
      containLabel: true
    },
    tooltip: {
      trigger: 'axis',
      backgroundColor: isDark ? 'rgba(48, 48, 54, 0.96)' : 'rgba(255, 255, 255, 0.95)',
      borderColor: isDark ? 'rgba(255, 255, 255, 0.12)' : 'rgba(0, 0, 0, 0.1)',
      textStyle: { color: isDark ? '#fff' : '#333', fontSize: 12 },
      formatter: tooltipFormatter
    },
    xAxis: {
      type: 'category',
      data: xData,
      boundaryGap: false,
      axisLabel: {
        fontSize: 10,
        color: isDark ? 'rgba(255, 255, 255, 0.55)' : 'rgba(0, 0, 0, 0.55)',
        formatter: (val) => val.slice(5)
      },
      axisLine: {
        lineStyle: { color: isDark ? 'rgba(255, 255, 255, 0.15)' : 'rgba(0, 0, 0, 0.15)' }
      }
    },
    yAxis: {
      type: 'value',
      scale: true,
      splitLine: {
        lineStyle: { color: isDark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(0, 0, 0, 0.06)' }
      },
      axisLabel: {
        fontSize: 10,
        color: isDark ? 'rgba(255, 255, 255, 0.55)' : 'rgba(0, 0, 0, 0.55)',
        formatter: valueFormatter
      }
    },
    dataZoom: [
      {
        type: 'inside',
        start: 0,
        end: 100
      }
    ],
    series: [
      {
        name,
        type: 'line',
        smooth: 0.25,
        showSymbol: yData.length <= 15,
        symbolSize: 6,
        data: yData,
        lineStyle: { width: 2.5, color },
        itemStyle: { color },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: color + (isDark ? '44' : '33') },
              { offset: 1, color: color + '00' }
            ]
          }
        }
      }
    ]
  }
}
