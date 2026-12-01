// Pages register themselves on import (pages/registry.ts). Add one by creating pages/<id>.tsx that calls
// registerPage(...) and importing it here, or from a UI extension's own index (docs/extending.md).
import '../styles/pages.css'
import './runs'

export { allPages, getPage, setView, settleView, view } from './registry'
