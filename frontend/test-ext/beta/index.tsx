// Test extension "beta" (test-ext/README.md): its own view, tool and registry items, and a module of alpha's.
import { registerColorMode, registerLegendBlock, registerMapProvider, registerSessionHook, registerWelcomePart } from '@chatlmp/ext/providers'
import { registerPage } from '@chatlmp/pages/registry'
import { registerTool } from '@chatlmp/tools/registry'
import { registerInspectorSection } from '@chatlmp/ui/inspector-registry'
import { Icon } from '@chatlmp/ui/icons'
import { ALPHA_ZONES } from '../alpha/shared'

registerPage({ id: 'beta-board', title: 'Beta board', description: 'Test page', key: '3', order: 81, icon: Icon.lab,
  Page: () => <div class="page">{ALPHA_ZONES.length} zones</div> })
registerTool({ id: 'beta-tool', title: 'Beta tool', key: '4', order: 91, icon: Icon.lab, needs: 'any case', kinds: ['*'],
  Panel: () => <div>beta</div> })
registerColorMode({ id: 'beta-zone', order: 35, option: { label: 'Seam' } })
registerLegendBlock({ id: 'beta-legend', Component: () => null })
registerMapProvider({ id: 'beta-map', dashed: () => false })
registerSessionHook({ id: 'beta-session' })
registerWelcomePart({ id: 'beta-welcome', clause: 'then try beta' })
registerInspectorSection({ kind: 'branch', order: 70, id: 'beta-row', Component: () => null })
