// Line icons drawn for Chat LMP (24×24, stroke = currentColor).
const P = (props: { d: string | string[]; size?: number; fill?: boolean; [k: string]: any }) => {
  const { d, size = 20, fill, ...rest } = props
  const paths = Array.isArray(d) ? d : [d]
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
      stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" {...(rest as any)}>
      {paths.map((p) => <path d={p} fill={fill ? 'currentColor' : 'none'} />)}
    </svg>
  )
}

export const Icon = {
  solve: (p: any) => <P {...p} d={['M13 2 4.5 13.5H11L10 22l8.5-11.5H13z']} />,
  outage: (p: any) => <P {...p} d={['M3 12h6', 'M15 12h6', 'M9.5 8.5 14.5 15.5', 'M9.5 15.5l1.6-2.2', 'M12.9 10.7l1.6-2.2']} />,
  build: (p: any) => <P {...p} d={['M5 6a2 2 0 1 0 0-.01', 'M7 6h5', 'M5 8v5', 'M17 14v6', 'M14 17h6', 'M5 15a2 2 0 1 0 0-.01', 'M7 15h4']} />,
  transfer: (p: any) => <P {...p} d={['M5 7a2 2 0 1 0 0-.01', 'M19 17a2 2 0 1 0 0-.01', 'M7 7h6a4 4 0 0 1 4 4v4', 'M14.5 12.5 17 15l2.5-2.5']} />,
  hosting: (p: any) => <P {...p} d={['M12 21s-6.5-5.6-6.5-10.5a6.5 6.5 0 0 1 13 0C18.5 15.4 12 21 12 21z', 'M12 13.5V7.5', 'M9.5 10 12 7.5l2.5 2.5']} />,
  contingency: (p: any) => <P {...p} d={['M12 3 2.8 19h18.4z', 'M12 9.5v4.5', 'M12 16.8v.2']} />,
  opf: (p: any) => <P {...p} d={['M4 19V9', 'M9.3 19V5', 'M14.6 19v-7', 'M20 19V3', 'M2.5 19h19']} />,
  lab: (p: any) => <P {...p} d={['M9 3h6', 'M10 3v6.2L4.6 18.4A1.7 1.7 0 0 0 6.1 21h11.8a1.7 1.7 0 0 0 1.5-2.6L14 9.2V3', 'M7.2 15h9.6']} />,
  undo: (p: any) => <P {...p} d={['M9 14 4 9l5-5', 'M4 9h10.5a5.5 5.5 0 0 1 0 11H11']} />,
  redo: (p: any) => <P {...p} d={['M15 14l5-5-5-5', 'M20 9H9.5a5.5 5.5 0 0 0 0 11H13']} />,
  theme: (p: any) => <P {...p} d={['M12 3a9 9 0 1 0 9 9c0-.8-.7-1.3-1.5-1.1A6.5 6.5 0 0 1 13 4.5c.2-.8-.3-1.5-1-1.5z']} />,
  close: (p: any) => <P {...p} d={['M6 6l12 12', 'M18 6 6 18']} />,
  chevron: (p: any) => <P {...p} d={['M9 6l6 6-6 6']} />,
  play: (p: any) => <P {...p} d={['M7 5v14l11-7z']} />,
  pause: (p: any) => <P {...p} d={['M8 5v14', 'M16 5v14']} />,
  target: (p: any) => <P {...p} d={['M12 3v3', 'M12 18v3', 'M3 12h3', 'M18 12h3', 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z']} />,
  search: (p: any) => <P {...p} d={['M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z', 'M20 20l-4-4']} />,
  keyboard: (p: any) => <P {...p} d={['M3 7h18v10H3z', 'M7 11h.01', 'M11 11h.01', 'M15 11h.01', 'M8 14h8']} />,
  layers: (p: any) => <P {...p} d={['M12 3 2 8l10 5 10-5z', 'M2 13l10 5 10-5']} />,
  market: (p: any) => <P {...p} d={['M3 20h18', 'M5 16l4-5 3.5 2.5L19 6', 'M15.5 6H19v3.5']} />,
  registry: (p: any) => <P {...p} d={['M8 6h12', 'M8 12h12', 'M8 18h12', 'M4 6h.01', 'M4 12h.01', 'M4 18h.01']} />,
  whatif: (p: any) => <P {...p} d={['M5 4v5a5 5 0 0 0 5 5h9', 'M16 11l3 3-3 3', 'M5 20v-2.5']} />,
  bolt: (p: any) => <P {...p} d={['M13 2 4.5 13.5H11L10 22l8.5-11.5H13z']} />,
  dayahead: (p: any) => <P {...p} d={['M4 6h16v14H4z', 'M4 10h16', 'M8 3v4', 'M16 3v4', 'M7 16.5l3-2.5 3 1.5 4-3.5']} />,
  scoreboard: (p: any) => <P {...p} d={['M12 3a6 6 0 1 0 0 12 6 6 0 0 0 0-12z', 'M9.5 9l2 2 3.5-3.5', 'M8.5 14.5 7 21l5-2.5 5 2.5-1.5-6.5']} />,
  upload: (p: any) => <P {...p} d={['M12 15V4', 'M7.5 8.5 12 4l4.5 4.5', 'M4 15v5h16v-5']} />,
  network: (p: any) => <P {...p} d={['M5 6a2 2 0 1 0 0-.01', 'M19 6a2 2 0 1 0 0-.01', 'M12 18a2 2 0 1 0 0-.01', 'M7 6h10', 'M6 7.7l5 8.6', 'M18 7.7l-5 8.6']} />,
  timeseries: (p: any) => <P {...p} d={['M3 20h18', 'M4 15l3.5-4 3 2.5 4-6 3 3.5L21 7', 'M14.5 3v17']} />,
  agent: (p: any) => <P {...p} d={['M4 4h16v16H4z', 'M7.5 9l3 3-3 3', 'M12.5 15h4']} />,
  runs: (p: any) => <P {...p} d={['M3.5 12a8.5 8.5 0 1 0 2.6-6.1', 'M3 4.5v4h4', 'M12 7.5V12l3 2']} />,
  edits: (p: any) => <P {...p} d={['M4 6h10', 'M4 11h8', 'M4 16h5', 'M13.5 20l.6-2.9 5.6-5.6a1.6 1.6 0 0 1 2.3 2.3l-5.6 5.6z']} />,
  link: (p: any) => <P {...p} d={['M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1', 'M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1']} />,
}

export function Mark() {
  return (
    <svg class="mark" viewBox="0 0 32 32" aria-hidden="true">
      <path d="M5 23 L12.5 9.5 L19 18.5 L27 6.5" fill="none" stroke="var(--mark-line)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" />
      <circle cx="12.5" cy="9.5" r="2.6" fill="var(--mark-dot)" />
      <circle cx="19" cy="18.5" r="2.6" fill="var(--mark-dot)" />
      <circle cx="5" cy="23" r="2.6" fill="var(--mark-line)" />
      <circle cx="27" cy="6.5" r="2.6" fill="var(--mark-line)" />
    </svg>
  )
}
