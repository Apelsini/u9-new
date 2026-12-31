(() => {
  const zone = document.getElementById('torrent-dropzone')
  const input = document.getElementById('torrent-file')
  const picked = document.getElementById('torrent-picked')
  if (!zone || !input) return

  const isTorrent = (file) => file && file.name.toLowerCase().endsWith('.torrent')

  const showPicked = () => {
    const file = input.files && input.files[0]
    if (picked) picked.textContent = file ? `Selected: ${file.name}` : 'No file chosen yet.'
  }

  input.addEventListener('change', showPicked)

  const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes('Files')

  ;['dragenter', 'dragover'].forEach((name) => {
    zone.addEventListener(name, (event) => {
      if (!hasFiles(event)) return
      event.preventDefault()
      event.dataTransfer.dropEffect = 'copy'
      zone.classList.add('is-dragover')
    })
  })

  zone.addEventListener('dragleave', (event) => {
    if (!zone.contains(event.relatedTarget)) zone.classList.remove('is-dragover')
  })

  zone.addEventListener('drop', (event) => {
    event.preventDefault()
    zone.classList.remove('is-dragover')
    const file = Array.from(event.dataTransfer?.files || []).find(isTorrent)
    if (!file) {
      if (picked) picked.textContent = 'Only .torrent files can be dropped here.'
      return
    }
    const transfer = new DataTransfer()
    transfer.items.add(file)
    input.files = transfer.files
    showPicked()
  })
})()

;(() => {
  const list = document.querySelector('#torrent-list[data-status-url]')
  if (!list) return

  const labels = {
    queued: 'В очереди — загрузка еще не началась',
    paused: 'На паузе',
    downloading: 'Скачивается на сервере',
    ready: 'Скачано на сервер — файлы можно скачать по одному',
    transferring: 'Подготовка файлов',
    failed: 'Ошибка загрузки',
    deleting: 'Удаляется',
  }

  const updateProgress = (element, value) => {
    if (!element) return
    const percent = Math.max(0, Math.min(100, Number(value) || 0))
    element.value = percent
    const text = element.parentElement?.querySelector('[data-download-percent]')
    if (text) text.textContent = `${percent.toFixed(1)}%`
  }

  const pad = (value) => String(value).padStart(2, '0')

  const formatTime = (iso) => {
    const date = new Date(iso)
    if (Number.isNaN(date.getTime())) return '—'
    return `${pad(date.getDate())}.${pad(date.getMonth() + 1)}.${date.getFullYear()} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  }

  const formatRate = (bytesPerSecond) => {
    const rate = Number(bytesPerSecond) || 0
    return `${(rate / 1e6).toFixed(2)} MB/s (${((rate * 8) / 1e6).toFixed(1)} Mbit/s)`
  }

  const formatDuration = (seconds) => {
    let rest = Math.max(0, Math.round(Number(seconds) || 0))
    const hours = Math.floor(rest / 3600)
    rest -= hours * 3600
    const minutes = Math.floor(rest / 60)
    const secs = rest - minutes * 60
    if (hours) return `${hours} h ${minutes} min ${secs} s`
    if (minutes) return `${minutes} min ${secs} s`
    return `${secs} s`
  }

  const formatSize = (bytes) => {
    const units = ['bytes', 'KB', 'MB', 'GB', 'TB']
    let value = Number(bytes) || 0
    let unit = 0
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024
      unit += 1
    }
    return unit ? `${value.toFixed(1)} ${units[unit]}` : `${value} ${units[0]}`
  }

  const renderTiming = (element, job) => {
    if (!element) return
    const timing = job.timing || {}
    const items = []
    const add = (label, value, className) => items.push({ label, value, className })

    if (job.status === 'downloading') add('Download speed', formatRate(timing.download_rate))
    if (timing.started_at) add('Download started', formatTime(timing.started_at))
    if (timing.finished_at) {
      add('Download finished', formatTime(timing.finished_at))
    } else if (job.status === 'downloading') {
      add(
        'Estimated finish',
        timing.eta_seconds != null
          ? `${formatTime(new Date(Date.now() + timing.eta_seconds * 1000).toISOString())} (in ${formatDuration(timing.eta_seconds)})`
          : 'Waiting for peers…'
      )
    }
    if (timing.average_rate) add('Average speed', formatRate(timing.average_rate))
    if (timing.duration_seconds != null && job.total_bytes) {
      add(
        'Summary',
        `${formatSize(job.total_bytes)} downloaded in ${formatDuration(timing.duration_seconds)}`,
        'torrent-job__summary'
      )
    }

    element.replaceChildren(
      ...items.map(({ label, value, className }) => {
        const group = document.createElement('div')
        if (className) group.className = className
        const term = document.createElement('dt')
        term.textContent = label
        const detail = document.createElement('dd')
        detail.textContent = value
        group.append(term, detail)
        return group
      })
    )
    element.hidden = !items.length
  }

  const downloadIcon = () => {
    const svgNs = 'http://www.w3.org/2000/svg'
    const svg = document.createElementNS(svgNs, 'svg')
    svg.setAttribute('class', 'icon')
    svg.setAttribute('aria-hidden', 'true')
    const use = document.createElementNS(svgNs, 'use')
    use.setAttribute('href', '#i-download')
    svg.append(use)
    return svg
  }

  const renderFiles = (row, job) => {
    const section = row.querySelector('[data-files-section]')
    const fileList = row.querySelector('[data-files-list]')
    if (!section || !fileList) return
    const files = job.files || []
    const signature = JSON.stringify(files.map((file) => [file.path, file.size]))
    if (fileList.dataset.signature !== signature) {
      fileList.dataset.signature = signature
      fileList.replaceChildren(
        ...files.map((file) => {
          const item = document.createElement('li')
          item.className = 'torrent-file'
          const info = document.createElement('div')
          info.className = 'torrent-file__info'
          const name = document.createElement('span')
          name.className = 'torrent-file__name'
          name.textContent = file.path
          name.title = file.path
          const size = document.createElement('span')
          size.className = 'torrent-file__size'
          size.textContent = formatSize(file.size)
          info.append(name, size)

          const actions = document.createElement('div')
          actions.className = 'torrent-file__actions'
          if (file.play_url) {
            const play = document.createElement('a')
            play.className = 'btn btn--sm btn--ghost'
            play.href = file.play_url
            play.target = '_blank'
            play.rel = 'noopener'
            play.textContent = file.media_kind === 'audio' ? 'Listen' : 'Watch'
            play.setAttribute('aria-label', `Open ${file.name} in the player`)
            actions.append(play)
          }
          const download = document.createElement('a')
          download.className = 'btn btn--sm btn--red'
          download.href = file.download_url
          download.setAttribute('download', '')
          download.setAttribute('aria-label', `Download ${file.name}`)
          download.append(downloadIcon(), 'Download')
          actions.append(download)

          item.append(info, actions)
          return item
        })
      )
    }
    const count = section.querySelector('[data-files-count]')
    if (count) count.textContent = String(files.length)
    const expiry = section.querySelector('[data-files-expiry]')
    if (expiry) {
      expiry.textContent = job.expires_at
        ? `Files are kept on the server until ${formatTime(job.expires_at).slice(0, 16)}.`
        : ''
    }
    section.hidden = !files.length
  }

  const refresh = async () => {
    try {
      const response = await fetch(list.dataset.statusUrl, {
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) return
      const data = await response.json()
      const present = new Set()

      for (const job of data.jobs || []) {
        const row = list.querySelector(`[data-job-id="${job.id}"]`)
        if (!row) continue
        present.add(String(job.id))
        const status = row.querySelector('[data-job-status]')
        const statusText = row.querySelector('[data-job-status-text]')
        const message = row.querySelector('[data-job-message]')
        const toggleForm = row.querySelector('[data-toggle-form]')
        const toggleLabel = row.querySelector('[data-toggle-label]')
        const orderControls = row.querySelector('[data-order-controls]')
        const retryForm = row.querySelector('[data-retry-form]')
        const deleteForm = row.querySelector('[data-delete-form]')
        renderFiles(row, job)

        if (status) status.textContent = labels[job.status] || job.status
        if (statusText) {
          statusText.textContent = `${labels[job.status] || job.status}${job.status === 'downloading' ? ` — ${Number(job.download_progress || 0).toFixed(1)}%` : ''}`
        }
        if (message) {
          message.textContent = job.error_message || ''
          message.hidden = !job.error_message
        }
        renderTiming(row.querySelector('[data-job-timing]'), job)
        updateProgress(row.querySelector('[data-download-progress]'), job.download_progress)
        if (toggleForm) toggleForm.hidden = !(job.can_pause || job.can_resume)
        if (toggleLabel) toggleLabel.textContent = job.can_resume ? 'Продолжить' : 'Пауза'
        if (orderControls) orderControls.hidden = !job.can_move
        if (retryForm) retryForm.hidden = !job.can_retry
        if (deleteForm) {
          deleteForm.hidden = !job.can_delete
          const deleteButton = deleteForm.querySelector('button')
          if (deleteButton) deleteButton.textContent = job.status === 'ready' ? 'Delete downloaded files' : 'Remove'
        }
      }

      for (const row of list.querySelectorAll('[data-job-id]')) {
        if (!present.has(row.dataset.jobId)) row.remove()
      }
      if (!list.querySelector('[data-job-id]')) {
        const empty = document.createElement('div')
        empty.className = 'empty-state'
        const text = document.createElement('p')
        text.textContent = 'Задача завершена, файлы на сервере удалены.'
        empty.append(text)
        list.replaceWith(empty)
        window.clearInterval(timer)
      }
    } catch {
      // Keep the last server-rendered state visible if polling is temporarily unavailable.
    }
  }

  const timer = window.setInterval(refresh, 2500)
  refresh()
})()
