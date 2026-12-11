import { useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { Button, PageHeader } from '@/components'

import { CollectionSubscriptions } from './CollectionSubscriptions'
import Watchlist from './Watchlist'

const TABS = ['collections', 'watchlist'] as const
type Tab = (typeof TABS)[number]

export default function Subscriptions() {
  const { t } = useTranslation('console')
  const [tab, setTab] = useState<Tab>('collections')

  function move(event: KeyboardEvent<HTMLDivElement>) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    const next = event.key === 'Home' ? 'collections'
      : event.key === 'End' ? 'watchlist'
      : tab === 'collections' ? 'watchlist' : 'collections'
    setTab(next)
    event.currentTarget.querySelector<HTMLButtonElement>(`#subscription-tab-${next}`)?.focus()
  }

  return (
    <div className="u-page">
      <PageHeader title={t('nav.watchlist')} />
      <div className="u-row u-row-wrap" role="tablist" aria-label={t('nav.watchlist')} onKeyDown={move}>
        {TABS.map(value => (
          <Button key={value} id={`subscription-tab-${value}`} role="tab"
            aria-selected={tab === value} aria-controls={`subscription-panel-${value}`}
            tabIndex={tab === value ? 0 : -1}
            variant={tab === value ? 'primary' : 'ghost'} onClick={() => setTab(value)}>
            {t(`collectionSubscriptions.${value}`)}
          </Button>
        ))}
      </div>
      {TABS.map(value => (
        <div key={value} id={`subscription-panel-${value}`} role="tabpanel"
          aria-labelledby={`subscription-tab-${value}`} hidden={tab !== value}>
          {tab === value && (value === 'collections' ? <CollectionSubscriptions /> : <Watchlist />)}
        </div>
      ))}
    </div>
  )
}
