(() => {
  const player = document.querySelector('[data-media-player]')
  const media = player?.querySelector('[data-media]')
  if (!player || !media) return

  const playButton = player.querySelector('[data-play]')
  const seek = player.querySelector('[data-seek]')
  const time = player.querySelector('[data-time]')
  const volume = player.querySelector('[data-volume]')
  const speed = player.querySelector('[data-speed]')
  const message = player.querySelector('[data-message]')

  const streamUrl = player.dataset.streamUrl
  const convertUrl = player.dataset.convertUrl
  let mode = player.dataset.mode === 'convert' ? 'convert' : 'native'
  let knownDuration = Number(player.dataset.duration) || 0
  let offset = 0
  let dragging = false

  const say = (text) => {
    if (message) message.textContent = text
  }

  const formatTime = (seconds) => {
    const total = Math.max(0, Math.floor(seconds || 0))
    const hours = Math.floor(total / 3600)
    const minutes = Math.floor((total % 3600) / 60)
    const secs = String(total % 60).padStart(2, '0')
    return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${secs}` : `${minutes}:${secs}`
  }

  const duration = () => {
    if (mode === 'convert') return knownDuration
    return Number.isFinite(media.duration) ? media.duration : 0
  }

  const position = () => (mode === 'convert' ? offset + media.currentTime : media.currentTime)

  const conversionSource = (start) => {
    const url = new URL(convertUrl, window.location.href)
    if (start > 0) url.searchParams.set('start', start.toFixed(2))
    return url.pathname + url.search
  }

  const load = (src, autoplay) => {
    media.src = src
    media.playbackRate = Number(speed?.value) || 1
    media.load()
    if (autoplay) media.play().catch(() => {})
  }

  const render = () => {
    const total = duration()
    const current = Math.min(position(), total || Infinity)
    if (seek && !dragging) seek.value = total ? String(Math.round((current / total) * 1000)) : '0'
    if (seek) seek.disabled = !total
    if (time) time.textContent = `${formatTime(current)} / ${total ? formatTime(total) : '--:--'}`
  }

  const switchToConversion = () => {
    if (mode === 'convert' || !convertUrl) return false
    mode = 'convert'
    offset = 0
    say('This file cannot be decoded by your browser. Converting it on the server — playback starts in a few seconds.')
    load(conversionSource(0), true)
    return true
  }

  const seekTo = (target) => {
    const total = duration()
    if (!total) return
    const clamped = Math.max(0, Math.min(target, total - 0.5))
    if (mode === 'native') {
      media.currentTime = clamped
      return
    }
    offset = clamped
    say('Seeking… the server restarts conversion from this point.')
    load(conversionSource(clamped), true)
    render()
  }

  playButton?.addEventListener('click', () => {
    if (media.paused) media.play().catch(() => say('Playback could not start. Try again or download the file.'))
    else media.pause()
  })

  media.addEventListener('click', () => playButton?.click())
  media.addEventListener('play', () => {
    if (playButton) {
      playButton.textContent = 'Pause'
      playButton.setAttribute('aria-label', 'Pause')
    }
  })
  media.addEventListener('pause', () => {
    if (playButton) {
      playButton.textContent = 'Play'
      playButton.setAttribute('aria-label', 'Play')
    }
  })
  media.addEventListener('playing', () => say(mode === 'convert' ? 'Playing (converted on the server).' : 'Playing.'))
  media.addEventListener('waiting', () => say('Buffering…'))
  media.addEventListener('ended', () => say('Finished.'))
  media.addEventListener('timeupdate', render)
  media.addEventListener('loadedmetadata', render)
  media.addEventListener('durationchange', render)
  media.addEventListener('error', () => {
    if (switchToConversion()) return
    say(
      mode === 'convert'
        ? 'Server conversion failed or is busy. Wait a moment and press Play again, or download the file.'
        : 'Your browser cannot play this file. Download it to watch in a desktop player.'
    )
  })

  seek?.addEventListener('input', () => {
    dragging = true
    const total = duration()
    if (time && total) time.textContent = `${formatTime((Number(seek.value) / 1000) * total)} / ${formatTime(total)}`
  })
  seek?.addEventListener('change', () => {
    dragging = false
    seekTo((Number(seek.value) / 1000) * duration())
  })

  volume?.addEventListener('input', () => {
    media.volume = Number(volume.value)
  })
  speed?.addEventListener('change', () => {
    media.playbackRate = Number(speed.value) || 1
  })

  player.querySelector('[data-fullscreen]')?.addEventListener('click', async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await media.requestFullscreen()
    } catch {
      say('Full screen is not available in this browser.')
    }
  })

  document.addEventListener('keydown', (event) => {
    const target = event.target
    if (target instanceof HTMLElement && target.closest('input, select, textarea, button')) return
    if (event.key === ' ' || event.key === 'k') {
      event.preventDefault()
      playButton?.click()
    } else if (event.key === 'ArrowRight') {
      seekTo(position() + 10)
    } else if (event.key === 'ArrowLeft') {
      seekTo(position() - 10)
    }
  })

  load(mode === 'convert' ? conversionSource(0) : streamUrl, false)
  render()
})()
