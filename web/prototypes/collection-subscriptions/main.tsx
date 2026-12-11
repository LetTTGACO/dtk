import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { Drawer, Sidebar, ToastProvider, TopBar } from '@/components'
import shell from '@/components/shell.module.css'
import { useIsMobile, useMediaQuery } from '@/hooks/useMediaQuery'
import { cn } from '@/lib/cn'
import { initI18n } from '@/lib/i18n'
import { initLanguage } from '@/lib/language'
import { createQueryClient } from '@/lib/query'
import { getResolvedTheme, initTheme } from '@/lib/theme'
import '@/styles/index.css'

import { CollectionSubscriptions } from './subscriptions'
import styles from './prototype.module.css'

const { hook } = memoryLocation({ path: '/watchlist', static: true })
const queryClient = createQueryClient()

function Preview() {
  const isMobile = useIsMobile()
  const compactDesktop = useMediaQuery('(min-width: 768px) and (max-width: 1023px)')
  const [collapsed, setCollapsed] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const sidebarCollapsed = collapsed || compactDesktop

  return (
    <div className={cn(shell.shell, styles.workspaceShell, sidebarCollapsed && shell.shellCollapsed)}
      data-sidebar-expanded={!sidebarCollapsed}>
      <a className={shell.skipLink} href="#main">跳到主内容</a>
      <Sidebar collapsed={sidebarCollapsed} onToggleCollapse={compactDesktop ? undefined : () => setCollapsed(value => !value)} />
      {isMobile && (
        <Drawer open={menuOpen} onClose={() => setMenuOpen(false)} title="控制台" side="start">
          <Sidebar embedded onNavigate={() => setMenuOpen(false)} />
        </Drawer>
      )}
      <div className={shell.main}>
        <TopBar onOpenNav={() => setMenuOpen(true)} />
        <main className={cn(shell.content, 'u-page')} id="main">
          <CollectionSubscriptions />
        </main>
      </div>
    </div>
  )
}

const stopThemeListener = initTheme()
document.documentElement.dataset.theme = getResolvedTheme()
initLanguage()
const i18n = initI18n()
i18n.addResource('zh', 'console', 'nav.watchlist', '订阅列表')
i18n.addResource('en', 'console', 'nav.watchlist', 'Subscriptions')

const root = document.getElementById('root')
if (!root) throw new Error('Missing prototype root')
const app = createRoot(root)
app.render(
  <QueryClientProvider client={queryClient}>
    <Router hook={hook}>
      <ToastProvider><Preview /></ToastProvider>
    </Router>
  </QueryClientProvider>,
)

import.meta.hot?.dispose(() => {
  app.unmount()
  stopThemeListener()
})
