// The chatlmp-ieso UI extension (CHATLMP_UI_EXT): IESO's sections of the Markets view, listed after chatlmp-markets'
// extension. It adds no view, no tool and no key: every section registers through the core's
// registerPanelSection with the ids `ieso:<panel>:<name>`, which the Markets view shows on IESO's panels only.
import { registerPanelSection } from '@chatlmp/ext/providers'
import { ComponentMap, ConstraintFlags, FilesTerms, Interties, Oemp, ReservesBySet, Scoreboard } from './sections'

const TOOL = 'markets'
registerPanelSection({ id: 'ieso:prices:components', tool: TOOL, order: 10, Component: ComponentMap })
registerPanelSection({ id: 'ieso:prices:interties', tool: TOOL, order: 20, Component: Interties })
registerPanelSection({ id: 'ieso:prices:oemp', tool: TOOL, order: 30, Component: Oemp })
registerPanelSection({ id: 'ieso:prices:terms', tool: TOOL, order: 40, Component: FilesTerms })
registerPanelSection({ id: 'ieso:constraints:flags', tool: TOOL, order: 10, Component: ConstraintFlags })
registerPanelSection({ id: 'ieso:reserves:sets', tool: TOOL, order: 10, Component: ReservesBySet })
registerPanelSection({ id: 'ieso:scoreboard:rungs', tool: TOOL, order: 10, Component: Scoreboard })