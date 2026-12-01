// When the browser refuses the clipboard (A.copy), the text is offered here to copy by hand: selected in a read-only
// field, so ⌘C / Ctrl+C is all it takes. It appears only after a person asked to copy, so the text stays one step away.
import { useLayoutEffect, useRef } from 'preact/hooks'
import * as S from '../store'
import { Icon } from './icons'
import { useModal } from './modal'

export function CopyDialog() {
  const d = S.copyFallback.value
  const ref = useRef<HTMLDivElement>(null)
  const area = useRef<HTMLTextAreaElement>(null)
  const close = () => (S.copyFallback.value = null)
  useModal(ref, !!d, close, area)
  useLayoutEffect(() => { area.current?.select() }, [d])
  if (!d) return null
  const lines = Math.min(8, Math.max(2, d.text.split('\n').length, Math.ceil(d.text.length / 60)))
  return (
    <div class="modal" role="presentation" onClick={close}>
      <div class="modal-card copy-fallback" role="dialog" aria-modal="true" aria-labelledby="cf-h" aria-describedby="cf-d" tabIndex={-1} ref={ref}
        onClick={(e) => e.stopPropagation()}>
        <header class="panel-h">
          <h2 id="cf-h">{d.what}</h2>
          <button class="icon-btn sm" aria-label="Close" title="Close (Esc)" onClick={close}><Icon.close size={16} /></button>
        </header>
        <div class="cf-body">
          {d.note && <p class="cf-note">{d.note}</p>}
          <p id="cf-d" class="muted small">The browser did not allow the copy. Copy it with ⌘C / Ctrl+C.</p>
          <textarea ref={area} readOnly rows={lines} aria-label={d.what} spellcheck={false} value={d.text}
            onFocus={(e) => (e.target as HTMLTextAreaElement).select()} />
          <div class="oc-actions"><span class="oc-spacer" /><button class="btn" onClick={close}>Done</button></div>
        </div>
      </div>
    </div>
  )
}
