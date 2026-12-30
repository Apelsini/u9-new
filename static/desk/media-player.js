(() => {
  const player = document.querySelector('[data-media-player]')
  const media = player?.querySelector('[data-media]')
  if (!player || !media) return

  const playButton = player.querySelector('[data-play]')
  const seek = player.querySelector('[data-seek]')
  const time = player.querySelector('[data-time]')
  const speed = player.querySelector('[data-speed]')
  const message = player.querySelector('[data-message]')
  const formatTime = (seconds) => {
    if (!Number.isFinite(seconds)) return '0:00'
    const whole = Math.floor(seconds)
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
  }
  const update = () => {
    const duration = Number.isFinite(media.duration) ? media.duration : 0
    const position = duration ? Math.round(media.currentTime / duration * 1000) : 0
    seek.value = String(position)
    time.textContent = `${formatTime(media.currentTime)} / ${formatTime(duration)}`
    playButton.textContent = media.paused ? 'Play' : 'Pause'
    playButton.setAttribute('aria-label', media.paused ? 'Play media' : 'Pause media')
  }

  playButton.addEventListener('click', async () => {
    try {
      if (media.paused) await media.play()
      else media.pause()
      message.textContent = media.paused ? 'Playback paused.' : 'Playing.'
    } catch {
      message.textContent = 'This format could not be played in this browser.'
    }
  })
  seek.addEventListener('input', () => {
    if (Number.isFinite(media.duration)) media.currentTime = Number(seek.value) / 1000 * media.duration
  })
  speed.addEventListener('change', () => { media.playbackRate = Number(speed.value) })
  media.addEventListener('loadedmetadata', update)
  media.addEventListener('timeupdate', update)
  media.addEventListener('play', update)
  media.addEventListener('pause', update)
  media.addEventListener('ended', () => {
    update()
    message.textContent = 'Playback finished.'
  })

  player.querySelector('[data-fullscreen]')?.addEventListener('click', async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await media.requestFullscreen()
    } catch {
      message.textContent = 'Full screen is unavailable in this browser.'
    }
  })
  update()
})()
