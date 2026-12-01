// The keyboard contract of a modal dialog (aria-modal): focus moves into it when it opens and back to what had focus
// when it closes, Tab and Shift+Tab cycle inside it, and Escape goes to the dialog's own close, which may refuse (an
// upload in flight). Its key handler runs in the capture phase, so the app's global keys never see a dialog's Escape.
import { useLayoutEffect, useRef } from 'preact/hooks'
import type { RefObject } from 'preact'

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/** `ref`: the dialog element (focusable: tabIndex -1). `focus`: what to focus on opening (default the dialog). */
export function useModal(ref: RefObject<HTMLElement | null>, open: boolean, onClose: () => void, focus?: RefObject<HTMLElement | null>) {
  const close = useRef(onClose)
  close.current = onClose
  useLayoutEffect(() => {
    if (!open) return
    const opener = document.activeElement as HTMLElement | null
    ;(focus?.current ?? ref.current)?.focus()
    const onKey = (e: KeyboardEvent) => {
      const card = ref.current
      if (!card) return
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        close.current()
        return
      }
      if (e.key !== 'Tab') return
      const items = [...card.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((x) => x.offsetParent !== null || x === document.activeElement)
      if (!items.length) { e.preventDefault(); card.focus(); return }
      const first = items[0], last = items[items.length - 1]
      const at = document.activeElement
      if (!card.contains(at)) { e.preventDefault(); (e.shiftKey ? last : first).focus() }
      else if (e.shiftKey && (at === first || at === card)) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && at === last) { e.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (opener && opener !== document.body && document.contains(opener)) opener.focus()
    }
  }, [open])
}
