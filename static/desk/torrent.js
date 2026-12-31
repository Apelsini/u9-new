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
    ready: 'Скачано на сервер — ожидает передачи на устройство',
    transferring: 'Передача на устройство',
    failed: 'Ошибка загрузки',
    deleting: 'Удаляется',
  }

  const updateProgress = (element, value) => {
    if (!element) return
    const percent = Math.max(0, Math.min(100, Number(value) || 0))
    element.value = percent
    const text = element.parentElement?.querySelector(
      element.hasAttribute('data-download-progress') ? '[data-download-percent]' : '[data-transfer-percent]'
    )
    if (text) text.textContent = `${percent.toFixed(1)}%`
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
        const transferSection = row.querySelector('[data-transfer-section]')
        const downloadForm = row.querySelector('[data-download-form]')
        const toggleForm = row.querySelector('[data-toggle-form]')
        const toggleLabel = row.querySelector('[data-toggle-label]')
        const orderControls = row.querySelector('[data-order-controls]')
        const retryForm = row.querySelector('[data-retry-form]')
        const deleteForm = row.querySelector('[data-delete-form]')
        const mediaList = row.querySelector('[data-media-list]')

        if (mediaList) {
          mediaList.replaceChildren()
          for (const media of job.media_files || []) {
            const link = document.createElement('a')
            link.className = 'btn btn--sm btn--ghost'
            link.href = media.url
            link.target = '_blank'
            link.rel = 'noopener'
            link.textContent = `Play ${media.name}`
            mediaList.append(link)
          }
          mediaList.hidden = !mediaList.childElementCount
        }

        if (status) status.textContent = labels[job.status] || job.status
        if (statusText) {
          statusText.textContent = `${labels[job.status] || job.status}${job.status === 'downloading' ? ` — ${Number(job.download_progress || 0).toFixed(1)}%` : job.status === 'transferring' ? ` — ${Number(job.transfer_progress || 0).toFixed(1)}%` : ''}`
        }
        if (message) {
          message.textContent = job.error_message || ''
          message.hidden = !job.error_message
        }
        updateProgress(row.querySelector('[data-download-progress]'), job.download_progress)
        updateProgress(row.querySelector('[data-transfer-progress]'), job.transfer_progress)
        if (transferSection) transferSection.hidden = job.status !== 'transferring'
        if (downloadForm) downloadForm.hidden = !job.can_download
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
