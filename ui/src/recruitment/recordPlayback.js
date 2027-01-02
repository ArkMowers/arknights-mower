import { publicAsset } from '@/utils/publicAsset'

// 回放只在当前页挂载。停留期间暂停时保留剩余时长，移动途中暂停时保留路径进度。
export function playBranch(article, scroller, reduced) {
  const pace = 940
  const control = article.querySelector('.rh-replay')
  if (!control) return null
  const bot = document.createElement('div')
  bot.className = 'rh-bot'
  bot.setAttribute('aria-hidden', 'true')
  const brand = new Image()
  brand.src = publicAsset('/favicon.ico')
  brand.alt = ''
  bot.append(brand)
  const steps = [...article.querySelectorAll('.rh-step')]
  let index = -1,
    timer = 0,
    playing = false,
    done = false,
    motion = null
  let remaining = 0,
    until = 0
  const locate = (el) => {
    const mark = el.querySelector('i').getBoundingClientRect(),
      box = article.getBoundingClientRect()
    return {
      x: Math.round(mark.left + mark.width / 2 - box.left),
      y: Math.round(mark.top + mark.height / 2 - box.top)
    }
  }
  function show(playingNow) {
    playing = playingNow
    const label = playing ? '暂停' : index >= 0 && !done ? '继续' : '回放'
    control.dataset.playing = playing
    control.querySelector('span').textContent = label
    control.setAttribute('aria-label', label === '回放' ? '回放 Mower 的操作' : label + '回放')
  }
  function cancel() {
    clearTimeout(timer)
    if (motion) {
      motion.onfinish = null
      motion.cancel()
    }
    motion = null
    bot.classList.remove('working')
    steps[index]?.classList.remove('working')
  }
  function clear() {
    cancel()
    steps.forEach((s) => s.classList.remove('traced', 'approaching'))
    article.classList.remove('rh-replaying')
    scroller.classList.remove('manual')
    bot.getAnimations({ subtree: true }).forEach((anim) => anim.cancel())
    index = -1
    bot.remove()
  }
  function followStep(step, first = false) {
    const outer = scroller.getBoundingClientRect()
    const row = step.getBoundingClientRect()
    const top = article.offsetTop
    const end = top + article.offsetHeight - scroller.clientHeight
    const current = scroller.scrollTop
    let target = current
    if (first) target = top
    else if (row.bottom > outer.bottom - 15)
      target = current + row.bottom - outer.bottom + Math.min(110, scroller.clientHeight * 0.22)
    else if (row.top < outer.top + 50) target = current + row.top - outer.top - 80
    if (Math.abs(target - current) > 1)
      scroller.scrollTo({
        top: Math.max(top, Math.min(end, target)),
        behavior: reduced.matches || first ? 'instant' : 'smooth'
      })
  }
  function dwell(ms) {
    remaining = ms
    until = performance.now() + ms
    timer = setTimeout(next, ms)
  }
  const at = (x, y, scale = 1) => 'translate3d(' + x + 'px,' + y + 'px,0) scale(' + scale + ')'
  function next() {
    const before = steps[index]
    cancel()
    if (!steps[index + 1]) {
      done = true
      show(false)
      article.classList.remove('rh-replaying')
      scroller.classList.remove('manual')
      const exit = bot.animate([{ opacity: 1 }, { opacity: 0 }], {
        duration: reduced.matches ? 0 : 230,
        fill: 'forwards'
      })
      exit.onfinish = () => {
        if (done) bot.remove()
      }
      return
    }
    const step = steps[++index]
    step.classList.add('approaching')
    followStep(step, index === 0)
    const { x, y } = locate(step)
    if (!bot.isConnected) article.append(bot)
    const path = []
    if (before) {
      const prev = locate(before)
      const same = step.parentNode === before.parentNode
      const joint =
        prev.x - (parseFloat(getComputedStyle(before).getPropertyValue('--joint')) - 3.5)
      path.push(
        { transform: at(prev.x, prev.y), offset: 0 },
        { transform: at(joint + 5, prev.y, 0.92), offset: 0.16 },
        { transform: at(joint, prev.y + 5, 0.91), offset: 0.25 },
        { transform: at(joint, y - 7, same ? 0.9 : 0.8), offset: 0.64 },
        { transform: at(joint + 3, y - 2, 0.92), offset: 0.73 },
        { transform: at(x - 3, y, 1), offset: 0.89 }
      )
    } else {
      path.push(
        { transform: at(x - 19, y, 0.64), opacity: 0.15, offset: 0 },
        { transform: at(x - 4, y, 1), opacity: 1, offset: 0.69 }
      )
    }
    path.push({ transform: at(x, y, 1.05), offset: 0.94 }, { transform: at(x, y), offset: 1 })
    bot.style.transform = at(x, y)
    const travel = reduced.matches ? 0 : Math.min(pace * 0.44, before ? 340 : 240)
    motion = bot.animate(path, { duration: travel, easing: 'cubic-bezier(.34,.02,.26,1)' })
    if (!reduced.matches)
      brand.animate(
        [
          { transform: 'rotate(0)' },
          { transform: 'rotate(-9deg)' },
          { transform: 'rotate(5deg)' },
          { transform: 'rotate(0)' }
        ],
        { duration: travel + 160 }
      )
    motion.onfinish = () => {
      if (!playing) return
      motion = null
      step.classList.remove('approaching')
      step.classList.add('traced', 'working')
      bot.classList.add('working')
      if (!reduced.matches) {
        const gain = step.querySelector('.rh-result > img')
        if (gain)
          gain.animate(
            [
              { transform: 'scale(1)' },
              { transform: 'scale(1.11)', offset: 0.42 },
              { transform: 'scale(1)' }
            ],
            { duration: 390, easing: 'ease-out' }
          )
        const chips = [...step.querySelectorAll('.rh-chips span')]
        chips.forEach((el, j) =>
          el.animate(
            [
              { opacity: 0, transform: 'translateY(4px)' },
              { opacity: 1, transform: 'none' }
            ],
            {
              duration: Math.min(240, pace * 0.32),
              delay: 55 + j * 26,
              fill: 'backwards',
              easing: 'cubic-bezier(.2,.75,.2,1)'
            }
          )
        )
      }
      dwell(Math.max(260, pace - travel))
    }
  }
  function start() {
    if (done || index === -1) {
      clear()
      done = false
      article.classList.add('rh-replaying')
      scroller.classList.add('manual')
      show(true)
      next()
      return
    }
    show(true)
    followStep(steps[index])
    if (motion) motion.play()
    else dwell(remaining)
  }
  function onClick() {
    if (playing) {
      clearTimeout(timer)
      if (motion) motion.pause()
      else remaining = Math.max(0, until - performance.now())
      show(false)
    } else start()
  }
  control.addEventListener('click', onClick)
  const resize = new ResizeObserver(() => {
    if (!bot.isConnected || !steps[index]) return
    const { x, y } = locate(steps[index])
    bot.style.transform = at(x, y)
  })
  resize.observe(article)
  return () => {
    resize.disconnect()
    control.removeEventListener('click', onClick)
    clear()
    show(false)
  }
}
