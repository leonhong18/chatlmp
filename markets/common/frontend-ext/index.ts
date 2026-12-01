// The chatlmp-markets UI extension (CHATLMP_UI_EXT; the core's docs/extending.md "UI extensions"): one Markets view,
// owned here, with a market switcher and the generic panels. Market packages add sections to its panels through the
// core's registerPanelSection (README.md, "Market sections"), never views of their own. Every module registers
// itself on import.
import './styles/markets.css'
import './markets'
