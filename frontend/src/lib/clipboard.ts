/**
 * Copy text to the clipboard from a click handler.
 *
 * `text` may be a promise (text fetched from the backend first). Where the
 * browser has `ClipboardItem`, the promise is handed to the clipboard
 * straight away, so the copy still counts as part of the click even though
 * the text arrives later. Otherwise the text is awaited and written with
 * `writeText`, or, in an older WebView without the async clipboard API,
 * through a hidden textarea. Rejects when nothing was copied.
 */
export async function copyText(text: string | Promise<string>): Promise<void> {
  const clip = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
  if (typeof text !== 'string' && clip?.write && typeof ClipboardItem !== 'undefined') {
    const blob = text.then((t) => new Blob([t], { type: 'text/plain' }))
    await clip.write([new ClipboardItem({ 'text/plain': blob })])
    return
  }
  const value = await text
  if (clip?.writeText) {
    await clip.writeText(value)
    return
  }
  const ta = document.createElement('textarea')
  ta.value = value
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  const ok = document.execCommand('copy')
  document.body.removeChild(ta)
  if (!ok) throw new Error('copy failed')
}
