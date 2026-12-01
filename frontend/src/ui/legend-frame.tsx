// The network legend's frame: the one complementary landmark ("Legend") that every legend sits in, the core's own and a
// case kind's (ext/providers.ts `CaseKind.Legend` gives only its content), so a kind's legend is reachable from a
// screen reader's landmark list without each kind having to make it so.
import type { ComponentChildren } from 'preact'

export function LegendFrame(props: { children: ComponentChildren }) {
  return <aside class="legend" aria-label="Legend">{props.children}</aside>
}
