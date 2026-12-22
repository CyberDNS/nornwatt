import './styles/main.css'
import { createApp } from 'vue'
import App from './App.vue'
import { registerFieldComponents } from './config/fields/index'
import { i18n } from './i18n'
import { applyInitialRoute, embedFromSearch } from './deeplink'
import { loadAppearance } from './stores/appearance'
import { loadRegional } from './stores/regional'
import { createAppRouter } from './router'

// Before the router reads the URL: ?view= / ?vehicle= and the page used last.
applyInitialRoute()
if (embedFromSearch) document.documentElement.classList.add('embed')

const app = createApp(App)
registerFieldComponents(app)
app.use(i18n)
app.use(createAppRouter())
app.mount('#app')
// The colours of the groups and devices (lib/colors), for every chart.
loadAppearance()
// How numbers, dates, times and units are written (lib/format).
loadRegional()
