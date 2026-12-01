// The UI extensions CHATLMP_UI_EXT names, loaded in order (scripts/extensions.mjs writes this module).
declare module 'virtual:chatlmp-ext' {
  const loaded: import('./host').ExtensionInfo[]
  export default loaded
}
