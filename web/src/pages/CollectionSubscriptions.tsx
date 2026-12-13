import { useState } from 'react'
import { useTranslation } from 'react-i18next'


import { Button, Card, ConfirmDialog, CopyableId, DataTable, Drawer, ErrorState, IdentitySelect, Input, ActivityIcon, AlertIcon, ArchiveIcon, PlugIcon, ChevronRightIcon, Modal, Select, type Column, type IdentitySelectRow, useToast } from '@/components'
import { useApiMutation, useApiQuery, useFormatters, useInvalidate } from '@/hooks'
import { apiDelete, apiGet, apiPatch, apiPost } from '@/lib/api'
import { paths } from '@/lib/endpoints'
import { POLL } from '@/lib/query'
import { intervalChoices } from '@/lib/scanIntervals'

import { Activity, DeliveryBadge, History, type Delivery, type Processing } from './CollectionActivity'
import styles from './Watchlist.module.css'

type Platform = 'douyin' | 'bilibili'
type Mode = 'watch' | 'download' | 'transcribe'
type Item = { content_id: string; title: string; web_url: string; kind?: 'article'; is_new?: boolean }
type Target = { platform: Platform; collection_id: string; identity?: string | null }
type Folder = { collection_id: string; name: string; is_public: boolean | null }
type FolderLookup = { platform: Platform; owner: string } | { platform: Platform; identity: string }
type Row = Target & {
  id: string
  identity_note?: string | null
  label: string | null
  mode: Mode
  mcp_count: number
  mcp_failures: number
  last_delivery: Delivery | null
  legacy: boolean
  delivery_failures?: number
  interval_seconds: number
  enabled: boolean
  last_scan_at: string | null
  baseline_at: string | null
  item_count: number
  new_count: number
  scan_state: 'queued' | 'running' | 'done' | 'failed' | null
  scan_error: { code?: string; message?: string } | null
}
type Detail = Row & { items: Item[]; processing: Processing[]; receivers: { id: string; key_name: string; expires_at: string }[] }
type Listing = {
  items: Row[]
  min_interval_seconds: number
  default_interval_seconds: number
  default_mode: Mode
  scheduled: boolean
}
type Settings = { label: string; mode: Mode; interval_seconds?: number; identity?: string }
const MODES = ['watch', 'download', 'transcribe'] as const
const KEY = ['admin', 'collection-subscriptions'] as const
const NUMBER_ID = /^[0-9]{1,32}$/
const RUNNING = ['queued', 'running']
const FIVE_MINUTES_SECONDS = 5 * 60
const MAX_CUSTOM_MINUTES = Math.floor(2_147_483_647 / 60)
const PREVIEW_WORK_LIMIT = 3

function Works({ items }: { items: Item[] }) {
  const { t } = useTranslation('console')
  return items.length ? (
    <ul className={styles.collectionWorks}>
      {items.map(item => <li key={item.content_id}>
        <a href={item.web_url} target="_blank" rel="noreferrer">{item.title || item.content_id}</a>
        {item.kind === 'article' && <span className="u-xs u-muted"> · {t('collectionSubscriptions.article')}</span>}
        {item.is_new && <span className="u-xs u-muted"> · {t('collectionSubscriptions.newItem')}</span>}
      </li>)}
    </ul>
  ) : <p className="u-muted">{t('collectionSubscriptions.emptyWorks')}</p>
}

function CollectionPreview({ items }: { items: Item[] }) {
  const { t } = useTranslation('console')
  const shown = items.slice(0, PREVIEW_WORK_LIMIT)
  const count = items.length

  return (
    <section className={styles.collectionPreview}>
      <header className={styles.previewHeader}>
        <h3>{t('collectionSubscriptions.previewTitle')}</h3>
        {count > 0 && <p className={`${styles.previewCount} u-xs u-muted`}>{count > shown.length
          ? t('collectionSubscriptions.previewCount', { count, shown: shown.length })
          : t('collectionSubscriptions.foundWorks', { count })}</p>}
      </header>
      {count > 0 ? <ol className={styles.previewWorks}>
        {shown.map(item => {
          const title = item.title || item.content_id
          return <li key={item.content_id}>
            <a className={styles.previewWork} href={item.web_url} target="_blank" rel="noreferrer" title={title}>
              {title}
            </a>
          </li>
        })}
      </ol> : <p className="u-muted">{t('collectionSubscriptions.emptyPreview')}</p>}
    </section>
  )
}

function SubscriptionEditor({ listing, editing, onClose, onSaved }: {
  listing: Listing; editing?: Row
  onClose: () => void; onSaved: () => void
}) {
  const { t } = useTranslation(['console', 'common'])
  const tr = (key: string) => t(`collectionSubscriptions.${key}`)
  const format = useFormatters()
  const toast = useToast()
  const [platform, setPlatform] = useState<Platform>(editing?.platform ?? 'douyin')
  const [access, setAccess] = useState('public')
  const [identity, setIdentity] = useState(editing?.identity ?? '')
  const [byId, setById] = useState(false)
  const [source, setSource] = useState('')
  const [folders, setFolders] = useState<Folder[] | null>(null)
  const [preview, setPreview] = useState<{ target: Target; items: Item[] } | null>(null)
  const [settings, setSettings] = useState(Boolean(editing))
  const [label, setLabel] = useState(editing?.label ?? '')
  const [interval, setInterval] = useState(editing?.interval_seconds ?? listing.default_interval_seconds)
  const [customMinutes, setCustomMinutes] = useState<string | null>(null)
  const [mode, setMode] = useState<Mode>(editing?.mode ?? listing.default_mode)
  const [invalid, setInvalid] = useState(false)
  const signedIn = access === 'identity'
  const direct = platform === 'douyin' || byId
  const minCustomMinutes = Math.ceil(listing.min_interval_seconds / 60)
  const savedInterval = editing?.interval_seconds ?? listing.default_interval_seconds
  const fitsCustomInput = savedInterval >= listing.min_interval_seconds && savedInterval % 60 === 0
  const availableIntervals = [listing.default_interval_seconds]
  if (listing.min_interval_seconds <= FIVE_MINUTES_SECONDS) availableIntervals.push(FIVE_MINUTES_SECONDS)
  if (!fitsCustomInput) availableIntervals.push(savedInterval)
  const secondsOptions = intervalChoices(listing.min_interval_seconds, availableIntervals)
  const custom = customMinutes !== null || !secondsOptions.includes(interval)
  const minutes = customMinutes ?? String(interval / 60)

  const identities = useApiQuery<IdentitySelectRow[]>({
    key: ['admin', 'identities', 'collection-subscriptions', platform],
    path: paths.identities.list,
    params: { platform, authenticated: true, limit: 200 },
    enabled: signedIn || Boolean(editing?.identity),
  })

  const find = useApiMutation((target: Target) => apiPost<{ items: Item[] }>(
    paths.collectionSubscriptions.preview, target, { taskTimeoutMs: 300_000 },
  ), { onSuccess: (data, target) => setPreview({ target, items: data.items }) })

  const listFolders = useApiMutation((lookup: FolderLookup) => 'identity' in lookup
    ? apiPost<{ items: Folder[] }>(paths.collectionSubscriptions.folders, lookup, { taskTimeoutMs: 300_000 })
    : apiGet<{ items: Folder[] }>(paths.collectionSubscriptions.platformFolders(lookup.platform), {
      params: NUMBER_ID.test(lookup.owner)
        ? { sec_user_id: lookup.owner, refresh: true } : { url: lookup.owner, refresh: true },
    }), {
    onSuccess: (data, lookup) => {
      const choices = 'identity' in lookup ? data.items : data.items.filter(folder => folder.is_public !== false)
      setFolders(choices)
      const first = choices[0]
      if (!('identity' in lookup) && choices.length === 1 && first) {
        setLabel(first.name)
        find.mutate({ platform: lookup.platform, collection_id: first.collection_id })
      }
    },
  })

  const save = useApiMutation<Row, Settings>((body) => editing
    ? apiPatch(paths.collectionSubscriptions.byId(editing.id), body)
    : apiPost(paths.collectionSubscriptions.list, { ...body, ...preview?.target }),
  { onSuccess: onSaved })

  function resetLookup() {
    setFolders(null)
    setPreview(null)
    setInvalid(false)
    find.reset()
    listFolders.reset()
  }

  const busy = find.isPending || listFolders.isPending
  const lookupError = find.error ?? listFolders.error
  const selectedIdentity = identities.data?.find(row => row.id === identity)
  const duplicate = preview && listing.items.some(row =>
    row.platform === preview.target.platform && row.collection_id === preview.target.collection_id,
  )
  return (
    <Modal open title={tr(editing ? 'edit' : 'subscribe')} onClose={onClose} footer={<>
      <Button variant="ghost" onClick={settings && !editing ? () => setSettings(false) : onClose}>
        {t(settings && !editing ? 'common:action.back' : 'common:action.cancel')}
      </Button>
      {settings ? <Button key="save-settings" variant="primary" type="submit" form="collection-subscription-settings" loading={save.isPending}>
        {editing ? t('common:action.save') : tr('confirm')}
      </Button> : <Button key="next-settings" variant="primary" onClick={event => {
        event.preventDefault()
        setSettings(true)
      }} disabled={!preview || busy || Boolean(duplicate)}>{tr('next')}</Button>}
    </>}>
      {settings ? <form id="collection-subscription-settings" className="u-stack" onSubmit={event => {
        event.preventDefault()
        const customValue = Number(minutes)
        if (custom && (customValue < minCustomMinutes || customValue > MAX_CUSTOM_MINUTES)) {
          toast.error(t('collectionSubscriptions.customIntervalRange', { minimum: minCustomMinutes, maximum: MAX_CUSTOM_MINUTES }))
          return
        }
        const seconds = custom ? customValue * 60 : interval
        save.mutate({ label, mode,
          interval_seconds: seconds === editing?.interval_seconds ? undefined : seconds,
          identity: editing && identity && identity !== editing.identity ? identity : undefined })
      }}>
        <Input label={tr('label')} value={label} maxLength={200} onChange={event => setLabel(event.target.value)} />
        {editing?.identity ? <IdentitySelect label={tr('identity')} identities={identities.data}
          platform={platform} signedInOnly emptyLabel={editing.identity} value={selectedIdentity ? identity : ''}
          disabled={identities.isPending || Boolean(identities.error) || save.isPending}
          error={identities.error?.message}
          onChange={event => setIdentity(event.target.value || editing.identity || '')} />
          : preview?.target.identity && <p className="u-xs u-muted">
            {t('collectionSubscriptions.pinnedIdentity', { identity: selectedIdentity?.note || preview.target.identity })}
          </p>}
        <Select label={tr('interval')} value={custom ? 'custom' : String(interval)} options={[
          ...secondsOptions.map(seconds => ({ value: String(seconds), label: format.duration(seconds * 1000) })),
          { value: 'custom', label: tr('customInterval') },
        ]} onChange={event => {
          const value = event.target.value
          if (value === 'custom') {
            setCustomMinutes(String(minCustomMinutes))
          } else {
            setInterval(Number(value))
            setCustomMinutes(null)
          }
        }} />
        {custom && <Input label={tr('customIntervalMinutes')} inputMode="numeric"
          value={minutes} pattern="[0-9]+" required onChange={event => {
            const value = event.target.value
            if (/^[0-9]*$/.test(value)) setCustomMinutes(value)
          }} />}
        <Select label={tr('modeLabel')} value={mode} options={MODES.map(value => ({
          value, label: tr(`mode.${value}`),
        }))} onChange={event => setMode(event.target.value as Mode)} />
        <p className="u-muted">{tr(editing?.legacy ? 'dot.legacyHint' : 'dot.hint')}</p>
        {!editing && <p className="u-muted">{tr('baselineHint')}</p>}
        {save.error && <p role="alert">{save.error.message}</p>}
      </form> : <div className="u-stack">
        <div className="u-form-row">
          <Select label={tr('platform')} value={platform} disabled={busy} options={[
            { value: 'douyin', label: tr('douyin') }, { value: 'bilibili', label: tr('bilibili') },
          ]} onChange={event => {
            setPlatform(event.target.value as Platform)
            setSource('')
            setIdentity('')
            resetLookup()
          }} />
          <Select label={tr('access')} value={access} disabled={busy} options={[
            { value: 'public', label: tr(platform === 'douyin' ? 'byId' : 'publicLookup') },
            { value: 'identity', label: tr('signedInLookup') },
          ]} onChange={event => {
            setAccess(event.target.value)
            setIdentity('')
            resetLookup()
          }} />
        </div>
        {signedIn ? <>
          <IdentitySelect label={tr('identity')} identities={identities.data} platform={platform} signedInOnly
            emptyLabel={tr('chooseIdentity')} value={identity} disabled={busy || identities.isPending}
            error={identities.error?.message} onChange={event => {
              const next = event.target.value
              setIdentity(next)
              setLabel('')
              resetLookup()
              if (next) listFolders.mutate({ platform, identity: next })
            }} />
          {identities.data?.length === 0 && <p className="u-muted">{tr('emptyIdentities')}</p>}
        </> : <form className="u-stack" onSubmit={event => {
          event.preventDefault()
          resetLookup()
          const value = source.trim()
          if (direct ? !NUMBER_ID.test(value) : !NUMBER_ID.test(value) && !/^https:\/\/space\.bilibili\.com\/[0-9]+(?:[/?#].*)?$/.test(value)) {
            setInvalid(true)
            return
          }
          setLabel('')
          if (direct) find.mutate({ platform, collection_id: value })
          else listFolders.mutate({ platform, owner: value })
        }}>
          <Input label={tr(direct ? 'id' : 'bilibiliOwner')} value={source} disabled={busy}
            autoComplete="off" inputMode={direct ? 'numeric' : 'text'}
            error={invalid ? tr(direct ? 'idError' : 'ownerError') : undefined}
            onChange={event => { setSource(event.target.value); resetLookup() }} />
          <div className="u-row u-wrap">
            <Button type="submit" variant="secondary" loading={busy}>{tr('lookup')}</Button>
            {platform === 'bilibili' && <Button variant="ghost" disabled={busy} onClick={() => {
              setById(!byId)
              setSource('')
              resetLookup()
            }}>{tr(direct ? 'byOwner' : 'byId')}</Button>}
          </div>
        </form>}
        {folders && (folders.length ? <Select label={tr(signedIn ? 'folder' : 'chooseFolder')} disabled={busy}
          value={preview?.target.collection_id ?? ''} options={[
            { value: '', label: tr(signedIn ? 'chooseAccountFolder' : 'chooseFolder'), disabled: true },
            ...folders.map(folder => ({
              value: folder.collection_id,
              label: signedIn && folder.is_public === false ? `${folder.name} · ${tr('privateFolder')}` : folder.name,
            })),
          ]} onChange={event => {
            setPreview(null)
            setLabel(folders.find(folder => folder.collection_id === event.target.value)?.name ?? '')
            find.mutate({ platform, collection_id: event.target.value, identity: signedIn ? identity : undefined })
          }} /> : <p>{tr(signedIn ? 'emptyAccountFolders' : 'emptyFolders')}</p>)}
        {lookupError && <p role="alert">{lookupError.message}</p>}
        {preview && <>
          <CollectionPreview items={preview.items} />
          {duplicate && <p role="alert">{tr('duplicate')}</p>}
        </>}
      </div>}
    </Modal>
  )
}

function SubscriptionDetails({
  row,
  receivers,
  onClose,
  onEdit,
  onScan,
  scanning,
}: {
  row: Row
  receivers: boolean
  onClose: () => void
  onEdit: () => void
  onScan: () => void
  scanning: boolean
}) {
  const { t } = useTranslation('console')
  const tr = (key: string) => t(`collectionSubscriptions.${key}`)
  const [subscriptions, select] = useState(receivers)
  const format = useFormatters()
  const details = useApiQuery<Detail>({
    key: [...KEY, row.id],
    path: paths.collectionSubscriptions.byId(row.id),
    poll: POLL.normal,
  })
  const data = details.data
  return (
    <Drawer
      open
      className={styles.collectionDrawer}
      title={row.label || row.collection_id}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onEdit}>{tr('edit')}</Button>
          <Button variant="primary" loading={scanning} onClick={onScan}>
            {tr('scanNow')}
          </Button>
        </>
      }
    >
      {details.error && <ErrorState error={details.error} onRetry={() => void details.refetch()} />}
      {data && (
        <div className="u-stack">
          <div className="u-row u-wrap">
            <strong>{tr(data.platform)}</strong>
            <span>{tr(data.enabled ? 'enabled' : 'paused')}</span>
            <span>{tr(`mode.${data.mode}`)}</span>
            <span>{format.duration(data.interval_seconds * 1000)}</span>
            <span>{t('collectionSubscriptions.foundWorks', { count: data.item_count })}</span>
          </div>
          <div className="u-row u-wrap">
            <span className="u-muted">{tr('scanIdentity')}</span>
            {data.identity ? (
              <>
                <span>{data.identity_note || tr('identity')}</span>
                <CopyableId value={data.identity} label={tr('identityId')} wrap />
              </>
            ) : (
              <span>{tr('scanAsGuest')}</span>
            )}
          </div>
          {row.legacy && <p className="u-muted">{tr('dot.legacyHint')}</p>}
          {data.scan_error && <p role="alert">{data.scan_error.message}</p>}
          <div className="u-row u-wrap">
            <Button
              variant={subscriptions ? 'ghost' : 'secondary'}
              aria-pressed={!subscriptions}
              onClick={() => select(false)}
            >
              {tr('processing.title')}
            </Button>
            <Button
              variant={subscriptions ? 'secondary' : 'ghost'}
              aria-pressed={subscriptions}
              onClick={() => select(true)}
            >
              {tr('dot.receivers')} · {data.receivers.length}
            </Button>
          </div>
          {subscriptions ? (
            <>
              {data.receivers.length === 0 && <p>{tr('dot.hint')}</p>}
              {data.receivers.map((sub) => (
                <Card key={sub.id} title={sub.key_name}>
                  <CopyableId value={sub.id} label={tr('dot.receivers')} wrap />
                  <p className="u-muted">
                    {t('collectionSubscriptions.dot.expires', { time: format.dateTime(sub.expires_at) })}
                  </p>
                </Card>
              ))}
            </>
          ) : (
            <>
              <History records={data.processing} />
              <details>
                <summary>
                  {t('collectionSubscriptions.newWorks', { count: data.new_count })} · {tr('works')}
                </summary>
                {data.baseline_at ? <Works items={data.items} /> : <p>{tr('waiting')}</p>}
              </details>
            </>
          )}
        </div>
      )}
    </Drawer>
  )
}

export function CollectionSubscriptions() {
  const { t } = useTranslation(['console', 'common'])
  const tr = (key: string) => t(`collectionSubscriptions.${key}`)
  const format = useFormatters()
  const toast = useToast()
  const invalidate = useInvalidate()
  const [editor, setEditor] = useState<Row | 'new' | null>(null)
  const [details, setDetails] = useState<Row | null>(null)
  const [remove, setRemove] = useState<Row | null>(null)
  const [platform, setPlatform] = useState('')
  const [receivers, setReceivers] = useState(false)
  const [filter, setFilter] = useState('all')
  const [activity, setActivity] = useState(false)
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const show = (row: Row, subs = false) => {
    setReceivers(subs)
    setDetails(row)
  }
  const switchView = (log: boolean, tab = 'all') => {
    setActivity(log)
    setFilter(tab)
    setOffset(0)
    setSearch('')
    setPlatform('')
  }
  const listing = useApiQuery<Listing>({ key: KEY, path: paths.collectionSubscriptions.list, poll: POLL.normal })
  const rows = listing.data?.items ?? []
  const refresh = () => void invalidate(KEY)
  const onError = (error: Error) => toast.error(error.message)
  const toggle = useApiMutation<Row, Row>(
    (row) => apiPatch(paths.collectionSubscriptions.byId(row.id), { enabled: !row.enabled }),
    { onSuccess: refresh, onError },
  )
  const scan = useApiMutation<{ count: number; new_count: number }, Row>(
    (row) => apiPost(paths.collectionSubscriptions.scan(row.id), undefined, { taskTimeoutMs: 300_000 }),
    { onSettled: refresh, onError },
  )
  const deletion = useApiMutation<{ removed: boolean }, Row>(
    (row) => apiDelete(paths.collectionSubscriptions.byId(row.id)),
    {
      onSuccess: () => {
        setRemove(null)
        refresh()
      },
      onError,
    },
  )
  const columns: Column<Row>[] = [
    {
      id: 'folder',
      header: tr('folder'),
      cell: (row) => (
        <div className={styles.cell}>
          <Button variant="ghost" className={styles.collectionName} onClick={() => show(row)}>
            {row.label || row.collection_id}
          </Button>
          <span className={`${styles.sub} u-truncate`} title={row.identity_note ?? undefined}>
            {row.identity
              ? t('collectionSubscriptions.scanAsLogin', {
                  name: row.identity_note || `${row.identity.slice(0, 8)}…`,
                })
              : tr('scanAsGuest')}
          </span>
        </div>
      ),
    },
    { id: 'platform', header: tr('platform'), cell: (row) => tr(row.platform) },
    { id: 'mode', header: tr('modeLabel'), cell: (row) => tr(`mode.${row.mode}`) },
    {
      id: 'receivers',
      header: tr('dot.receivers'),
      cell: (row) => (
        <div>
          <Button size="sm" variant="ghost" icon={<PlugIcon />} onClick={() => show(row, true)}>
            {row.mcp_count ? t('collectionSubscriptions.dot.count', { count: row.mcp_count }) : tr('dot.none')}
          </Button>
          {row.legacy && <div className="u-xs u-muted">{tr('dot.legacy')}</div>}
        </div>
      ),
    },
    {
      id: 'notification',
      header: tr('dot.delivery'),
      cell: (row) => (
        <button className={styles.receipt} onClick={() => show(row)}>
          {row.last_delivery ? (
            <>
              <DeliveryBadge state={row.last_delivery.state} />
              <span className="u-xs u-muted">{format.relative(row.last_delivery.updated_at)}</span>
            </>
          ) : (
            tr('dot.missing')
          )}
          {Boolean((row.delivery_failures ?? 0) + row.mcp_failures) && row.last_delivery?.state !== 'failed' && (
            <span className="u-xs u-danger">
              {t('collectionSubscriptions.dot.otherFailures', {
                count: row.mcp_failures + (row.delivery_failures ?? 0),
              })}
            </span>
          )}
        </button>
      ),
    },
    {
      id: 'scan',
      header: tr('scan'),
      cell: (row) => (
        <div>
          {row.last_scan_at ? format.relative(row.last_scan_at) : tr('waiting')}
          <div className="u-xs u-muted">{format.duration(row.interval_seconds * 1000)}</div>
          {row.scan_state === 'failed' && <div role="status">{tr('scanFailed')}</div>}
          {RUNNING.includes(row.scan_state ?? '') && <div role="status">{tr('scanning')}</div>}
        </div>
      ),
    },
    { id: 'works', header: tr('works'), cell: (row) => row.item_count },
    { id: 'state', header: tr('state'), cell: (row) => tr(row.enabled ? 'enabled' : 'paused') },
    {
      id: 'actions',
      header: tr('actions'),
      cell: (row) => (
        <div className="u-row u-wrap">
          <Button
            size="sm"
            variant="secondary"
            loading={scan.isPending && scan.variables?.id === row.id}
            disabled={RUNNING.includes(row.scan_state ?? '')}
            onClick={() => scan.mutate(row)}
          >
            {tr('scanNow')}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setEditor(row)}>
            {tr('edit')}
          </Button>
          <Button size="sm" variant="ghost" disabled={toggle.isPending} onClick={() => toggle.mutate(row)}>
            {tr(row.enabled ? 'pause' : 'resume')}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setRemove(row)}>
            {tr('remove')}
          </Button>
        </div>
      ),
    },
  ]
  const filters = (
    <div className={styles.filters}>
      <Input
        type="search"
        maxLength={200}
        aria-label={tr(activity ? 'dot.searchWorks' : 'dot.search')}
        placeholder={tr(activity ? 'dot.searchWorks' : 'dot.search')}
        value={search}
        onChange={(e) => {
          setSearch(e.target.value)
          setOffset(0)
        }}
      />
      <Select
        aria-label={tr('platform')}
        value={platform}
        options={[
          { value: '', label: tr('all') },
          { value: 'douyin', label: tr('douyin') },
          { value: 'bilibili', label: tr('bilibili') },
        ]}
        onChange={(event) => {
          setPlatform(event.target.value)
          setOffset(0)
        }}
      />
    </div>
  )
  const stats = [
    ['all', tr('subscribed'), rows.length, ArchiveIcon],
    ['enabled', tr('enabled'), rows.filter((row) => row.enabled).length, ActivityIcon],
    ['subscriptions', tr('dot.subscriptions'), rows.reduce((sum, row) => sum + row.mcp_count, 0), PlugIcon],
    [
      'failed',
      tr('processing.deliveryFailed'),
      rows.reduce((sum, row) => sum + (row.delivery_failures ?? 0) + row.mcp_failures, 0),
      AlertIcon,
    ],
  ] as const
  const visible = rows.filter(
    (row) =>
      (!platform || row.platform === platform) &&
      (filter !== 'enabled' || row.enabled) &&
      (filter !== 'subscriptions' || row.mcp_count > 0) &&
      (row.label || row.collection_id).toLowerCase().includes(search.trim().toLowerCase()),
  )
  return (
    <div className="u-stack">
      <div className={styles.metrics}>
        {stats.map(([id, label, n, Icon]) => (
          <button
            key={id}
            className={styles.stat}
            aria-pressed={filter === id}
            onClick={() => switchView(id === 'failed', id)}
          >
            <span className={styles.metricIcon} data-kind={n ? id : 'all'}>
              <Icon size={19} />
            </span>
            <span>
              <span className="u-muted">{label}</span>
              <strong>{listing.isLoading ? '…' : format.number(n)}</strong>
            </span>
            <ChevronRightIcon className={styles.arrow} />
          </button>
        ))}
      </div>
      {listing.data && !listing.data.scheduled && <p className="u-muted">{tr('schedulingOff')}</p>}
      {listing.error && <ErrorState error={listing.error} onRetry={() => void listing.refetch()} />}
      <Card
        title={activity ? tr('dot.activity') : tr('subscribed')}
        actions={
          <Button variant="primary" disabled={!listing.data} onClick={() => setEditor('new')}>
            {tr('subscribe')}
          </Button>
        }
      >
        <div className="u-row u-wrap">
          <Button
            variant={activity ? 'ghost' : 'secondary'}
            aria-pressed={!activity}
            onClick={() => switchView(false)}
          >
            {tr('dot.folders')}
          </Button>
          <Button
            variant={activity ? 'secondary' : 'ghost'}
            aria-pressed={activity}
            onClick={() => switchView(true)}
          >
            {tr('dot.activity')}
          </Button>
          {filter !== 'all' && (
            <Button size="sm" onClick={() => switchView(activity)}>
              {tr('dot.reset')}
            </Button>
          )}
        </div>
        {activity && filters}
        {activity ? (
          <Activity
            search={search.trim()}
            platform={platform}
            offset={offset}
            setOffset={setOffset}
            failed={filter === 'failed'}
            onFailed={(v) => {
              setFilter(v ? 'failed' : 'all')
              setOffset(0)
            }}
          />
        ) : (
          <DataTable
            toolbar={filters}
            columns={columns}
            rows={visible}
            getRowId={(row) => row.id}
            loading={listing.isLoading}
            emptyTitle={tr(rows.length ? 'dot.empty' : 'empty')}
          />
        )}
      </Card>
      {editor && listing.data && (
        <SubscriptionEditor
          listing={listing.data}
          editing={editor === 'new' ? undefined : editor}
          onClose={() => setEditor(null)}
          onSaved={() => {
            setEditor(null)
            switchView(false)
            refresh()
          }}
        />
      )}
      {details && (
        <SubscriptionDetails
          row={details}
          receivers={receivers}
          onClose={() => setDetails(null)}
          scanning={scan.isPending && scan.variables?.id === details.id}
          onScan={() => scan.mutate(details)}
          onEdit={() => {
            setEditor(details)
            setDetails(null)
          }}
        />
      )}
      <ConfirmDialog
        open={Boolean(remove)}
        title={tr('remove')}
        description={remove?.label || remove?.collection_id || ''}
        confirmLabel={tr('remove')}
        onCancel={() => setRemove(null)}
        danger
        onConfirm={() => {
          if (remove) deletion.mutate(remove)
        }}
        loading={deletion.isPending}
      />
    </div>
  )
}
