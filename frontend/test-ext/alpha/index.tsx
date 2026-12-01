// Test extension "alpha" (test-ext/README.md): a view, a tool, a kind of case and an item in most registries.
import { registerCaseKind, registerColorMode, registerLegendBlock, registerMapProvider, registerSessionHook, registerWelcomePart } from '@chatlmp/ext/providers'
import { registerPage } from '@chatlmp/pages/registry'
import { registerTool } from '@chatlmp/tools/registry'
import { registerInspectorSection } from '@chatlmp/ui/inspector-registry'
import { Icon } from '@chatlmp/ui/icons'
import { ALPHA_ZONES } from './shared'

registerPage({ id: 'alpha-board', title: 'Alpha board', description: 'Test page', key: '1', order: 81, icon: Icon.lab,
  Page: () => <div class="page">{ALPHA_ZONES.join(', ')}</div> })
registerTool({ id: 'alpha-tool', title: 'Alpha tool', key: '2', order: 91, icon: Icon.lab, needs: 'alpha cases', kinds: ['alpha'],
  Panel: () => <div>alpha</div> })
registerCaseKind({ id: 'alpha', defaultTool: 'alpha-tool', editable: false })
registerColorMode({ id: 'alpha-zone', order: 35, option: { label: 'Zone' }, applies: (net) => net.case.kind === 'alpha' })
registerLegendBlock({ id: 'alpha-legend', Component: () => null })
registerMapProvider({ id: 'alpha-map', dashed: () => false })
registerSessionHook({ id: 'alpha-session' })
registerWelcomePart({ id: 'alpha-welcome', clause: 'then try alpha' })
registerInspectorSection({ kind: 'branch', order: 70, id: 'alpha-row', Component: () => null })
