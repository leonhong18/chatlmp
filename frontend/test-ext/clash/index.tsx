// Test extension "clash" (test-ext/README.md): a tool with alpha's id, which must stop the app at start-up.
import { registerTool } from '@chatlmp/tools/registry'
import { Icon } from '@chatlmp/ui/icons'

registerTool({ id: 'alpha-tool', title: 'Clashing tool', key: '5', order: 92, icon: Icon.lab, needs: 'any case', Panel: () => <div>clash</div> })
