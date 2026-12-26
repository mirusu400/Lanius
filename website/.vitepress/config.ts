import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitepress'

const require = createRequire(import.meta.url)
const vueRuntime = require.resolve('vue/dist/vue.runtime.esm-bundler.js')
const vueServerRenderer = fileURLToPath(import.meta.resolve('vue/server-renderer'))

const repo = 'https://github.com/mirusu400/Lanius'
const siteUrl = 'https://lanius.app'
const homepagePaths: Record<string, string> = {
  'index.md': '/',
  'ko/index.md': '/ko/',
}

// This function is embedded in the page head and runs before hydration.
function selectHomepageLanguage() {
  const key = 'lanius-homepage-language'
  document.addEventListener('click', (event) => {
    if (!(event.target instanceof Element)) return
    const link = event.target.closest<HTMLAnchorElement>(
      '.VPNavBarTranslations a, .VPNavScreenTranslations a, .VPNavBarExtra .translations a'
    )
    if (!link || !['/', '/ko/'].includes(link.pathname)) return
    try {
      localStorage.setItem(key, link.pathname === '/ko/' ? 'ko' : 'en')
    } catch { /* Storage may be disabled. */ }
  }, true)

  if (location.pathname !== '/' && location.pathname !== '/index.html') return
  try {
    if (localStorage.getItem(key) === 'ko') {
      location.replace('/ko/' + location.search + location.hash)
    }
  } catch { /* Storage may be disabled. */ }
}

export default defineConfig({
  title: 'Lanius',
  description: 'The local-first web security workspace built on mitmproxy for humans and AI agents.',
  locales: {
    root: { label: 'English', lang: 'en' },
    ko: {
      label: '한국어',
      lang: 'ko',
      description: '브라우저 트래픽을 캡처하고 로컬에서 테스트하는 웹 보안 프록시',
      themeConfig: {
        langMenuLabel: '언어 선택',
        nav: [
          { text: '제품 둘러보기', link: '/showcase' },
          { text: '기능 비교', link: '/ko/#comparison' },
          { text: '문서', link: '/features' },
          { text: '플러그인', link: '/plugins-sdk' },
          { text: '릴리스', link: `${repo}/releases` },
        ],
      },
    },
  },
  head: [
    ['script', {}, `(${selectHomepageLanguage.toString()})()`],
    ['link', { rel: 'icon', href: '/app_icon.png' }],
    ['meta', { property: 'og:title', content: 'Lanius' }],
    ['meta', { property: 'og:description', content: 'The local-first web security workspace built on mitmproxy for humans and AI agents.' }],
    ['meta', { property: 'og:image', content: `${siteUrl}/lanius_social_preview.png` }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
  ],
  transformPageData(pageData) {
    const path = homepagePaths[pageData.relativePath]
    if (!path) return

    const url = siteUrl + path
    pageData.frontmatter.head = [
      ...(pageData.frontmatter.head ?? []),
      ['link', { rel: 'canonical', href: url }],
      ['meta', { property: 'og:type', content: 'website' }],
      ['meta', { property: 'og:url', content: url }],
      ['meta', { property: 'og:title', content: pageData.title }],
      ['meta', { property: 'og:description', content: pageData.description }],
    ]
  },
  // The wiki is the existing docs/ directory; this website is presentation only.
  srcDir: '../docs',
  srcExclude: ['research/**', 'plugin-platform-status.md'],
  rewrites: {
    'releases/v0.2.0.md': 'releases/v0-2-0.md',
    'releases/v0.3.0.md': 'releases/v0-3-0.md',
    'releases/v0.4.0.md': 'releases/v0-4-0.md',
    'releases/v0.5.0.md': 'releases/v0-5-0.md',
    'releases/v0.6.0.md': 'releases/v0-6-0.md',
    'releases/v0.7.0.md': 'releases/v0-7-0.md',
    'releases/v0.8.0.md': 'releases/v0-8-0.md',
    'releases/v0.9.0.md': 'releases/v0-9-0.md',
    'releases/v0.10.0.md': 'releases/v0-10-0.md',
  },
  cleanUrls: true,
  sitemap: {
    hostname: siteUrl,
  },
  vite: {
    // docs/ lives outside the website root, so bare imports from markdown
    // modules cannot walk up to website/node_modules. Pin vue to this
    // project's copy so the outside-root importers resolve it too.
    // Static assets follow VitePress convention: docs/public/.
    resolve: {
      alias: [
        { find: /^vue$/, replacement: vueRuntime },
        { find: /^vue\/server-renderer$/, replacement: vueServerRenderer },
      ],
    },
    server: {
      fs: {
        allow: ['..'],
      },
    },
  },
  themeConfig: {
    logo: '/lanius_mascot_transparent.png',
    siteTitle: 'Lanius',
    i18nRouting: false,
    nav: [
      { text: 'Showcase', link: '/showcase' },
      { text: 'Compare', link: '/#comparison' },
      { text: 'Wiki', link: '/features' },
      { text: 'Plugins', link: '/plugins-sdk' },
      { text: 'Releases', link: `${repo}/releases` },
    ],
    sidebar: {
      '/': [
        {
          text: 'Overview',
          items: [
            { text: 'Showcase', link: '/showcase' },
            { text: 'Features', link: '/features' },
          ],
        },
        {
          text: 'Proxy',
          items: [
            { text: 'Dashboard', link: '/dashboard' },
            { text: 'Proxy History', link: '/proxy' },
            { text: 'Intercept', link: '/intercept' },
            { text: 'WebSockets', link: '/websockets' },
            { text: 'Target', link: '/target' },
            { text: 'Raw TCP', link: '/raw-tcp' },
            { text: 'Logger', link: '/logger' },
            { text: 'Lockdown Mode', link: '/lockdown-mode' },
          ],
        },
        {
          text: 'Testing',
          items: [
            { text: 'Replay', link: '/replay' },
            { text: 'Fuzzer', link: '/fuzzer' },
            { text: 'Decoder and Diff', link: '/decoder-diff' },
            { text: 'Issues', link: '/issues' },
          ],
        },
        {
          text: 'Platform',
          items: [
            { text: 'Projects', link: '/projects' },
            { text: 'AI Agents', link: '/ai-agents' },
            { text: 'Settings', link: '/settings' },
            { text: 'Usage Analytics', link: '/usage-analytics' },
            { text: 'Cookie Import', link: '/cookie-import' },
          ],
        },
        {
          text: 'Plugins',
          items: [
            { text: 'Plugin SDK', link: '/plugins-sdk' },
            { text: 'Plugin Packages', link: '/plugin-packages' },
            { text: 'Plugin Catalogues', link: '/plugin-catalogues' },
            { text: 'Plugin Scanner', link: '/plugin-scanner' },
            { text: 'Plugin MCP Tools', link: '/plugin-mcp' },
          ],
        },
        {
          text: 'Notes',
          items: [
            { text: 'Theme Palette Sources', link: '/theme-sources' },
            { text: 'Release 0.10.0', link: '/releases/v0-10-0' },
            { text: 'Release 0.9.0', link: '/releases/v0-9-0' },
            { text: 'Release 0.8.0', link: '/releases/v0-8-0' },
            { text: 'Release 0.7.0', link: '/releases/v0-7-0' },
            { text: 'Release 0.6.0', link: '/releases/v0-6-0' },
            { text: 'Release 0.5.0', link: '/releases/v0-5-0' },
            { text: 'Release 0.4.0', link: '/releases/v0-4-0' },
            { text: 'Release 0.3.0', link: '/releases/v0-3-0' },
            { text: 'Release 0.2.0', link: '/releases/v0-2-0' },
          ],
        },
      ],
    },
    socialLinks: [{ icon: 'github', link: repo }],
    outline: 'deep',
  },
})
