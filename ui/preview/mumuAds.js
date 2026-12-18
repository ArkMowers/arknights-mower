export function createMumuAdPreview() {
  const mumuAds = {
    startup: { state: 'available', version: '6.8.8.0' },
    messages: { state: 'available' },
    telemetry: { state: 'available' },
    updates: { state: 'available' },
    channel: { state: 'available', current: 'gw-win' }
  }
  return (action) => {
    if (['apply_channel_arknights', 'apply_channel_onmyoji'].includes(action)) {
      mumuAds.channel = {
        state: 'applied',
        original: mumuAds.channel.original || mumuAds.channel.current,
        current: action === 'apply_channel_arknights' ? 'yxmrfz2' : 'yx-yys'
      }
    } else if (action === 'restore_channel') {
      mumuAds.channel = {
        state: 'available',
        current: mumuAds.channel.original || mumuAds.channel.current
      }
    } else if (action !== 'status') {
      const match = /^(apply|restore)_(startup|messages|telemetry|updates)$/.exec(action)
      if (!match) throw new Error('不支持该操作')
      mumuAds[match[2]].state = match[1] === 'apply' ? 'applied' : 'available'
    }
    return structuredClone(mumuAds)
  }
}
