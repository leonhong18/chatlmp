// NYISO's sections of the Markets view: the market's own content in the generic panels, through the core's
// `registerPanelSection`, so the view stays one view with one key (chatlmp-markets' frontend-ext/README.md,
// "Market sections"). Load it after chatlmp-markets' extension:
//   CHATLMP_UI_EXT=<chatlmp-markets>/frontend-ext:<chatlmp-nyiso>/frontend-ext
import { registerPanelSection } from '@chatlmp/ext/providers'
import './styles.css'
import { ComponentMap, NestedReserves, PenaltyConstraints, RungLadder } from './sections'

const VIEW = 'markets'
registerPanelSection({ id: 'nyiso:prices:components', tool: VIEW, order: 10, Component: ComponentMap })
registerPanelSection({ id: 'nyiso:constraints:penalty', tool: VIEW, order: 10, Component: PenaltyConstraints })
registerPanelSection({ id: 'nyiso:reserves:nested', tool: VIEW, order: 10, Component: NestedReserves })
registerPanelSection({ id: 'nyiso:scoreboard:ladder', tool: VIEW, order: 10, Component: RungLadder })
