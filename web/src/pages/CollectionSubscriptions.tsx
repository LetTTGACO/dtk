import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'wouter'

import { Button, Card, ConfirmDialog, CopyableId, DataTable, Drawer, ErrorState, IdentitySelect, Input, MetricTile, Modal, Select, type Column, type IdentitySelectRow, useToast } from '@/components'
import { useApiMutation, useApiQuery, useFormatters, useInvalidate, useSession } from '@/hooks'
import { apiDelete, apiGet, apiPatch, apiPost } from '@/lib/api'
import { paths } from '@/lib/endpoints'
import { POLL } from '@/lib/query'
import { intervalChoices } from '@/lib/scanIntervals'

import { ChannelManager, type CollectionChannel } from './CollectionChannels'
import styles from './Watchlist.module.css'

type Platform = 'douyin' | 'bilibili'
type Mode = 'watch' | 'download' | 'transcribe'
type Processing = {
  event_id: string
  title: string
  content_id: string
  state: 'pending' | 'downloading' | 'transcribing' | 'saving_article' | 'notifying' | 'done' | 'failed'
  error: string | null
  failed_stage: string | null
  download_id: string | null
  transcription_id: string | null
  transcription_status: 'with_text' | 'no_text' | 'skipped_image_album' | 'skipped_article' | null
  channel: string | null
}
type Item = { content_id: string; title: string; web_url: string; kind?: 'article'; is_new?: boolean }
type Target = { platform: Platform; collection_id: string; identity?: string | null }
type Folder = { collection_id: string; name: string; is_public: boolean | null }
type FolderLookup = { platform: Platform; owner: string } | { platform: Platform; identity: string }
type Row = Target & {
  id: string
  identity_note?: string | null
  label: string | null
  mode: Mode
  channel_id: string | null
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
type Detail = Row & { items: Item[]; processing: Processing[] }
type Listing = {
  items: Row[]
  channels: CollectionChannel[]
  min_interval_seconds: number
  default_interval_seconds: number
  default_mode: Mode
  scheduled: boolean
}
type Settings = { label: string; mode: Mode; channel_id: string | null; interval_seconds?: number; identity?: string }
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
  const [channel, setChannel] = useState(editing?.channel_id ?? '')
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
        save.mutate({ label, mode, channel_id: channel || null,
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
        <Select label={tr('completion')} value={channel}
          description={channel ? tr(`completionHint.${mode}`) : undefined}
          options={[{ value: '', label: tr('channel.off') }, ...listing.channels.map(entry => ({
            value: entry.id, label: entry.name,
          }))]} onChange={event => setChannel(event.target.value)} />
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

function SubscriptionDetails({ row, onClose }: { row: Row; onClose: () => void }) {
  const { t } = useTranslation('console')
  const tr = (key: string) => t(`collectionSubscriptions.${key}`)
  const details = useApiQuery<Detail>({ key: [...KEY, row.id], path: paths.collectionSubscriptions.byId(row.id), poll: POLL.normal })
  const invalidate = useInvalidate()
  const toast = useToast()
  const retry = useApiMutation<{ event_id: string }, string>(
    eventId => apiPost(paths.collectionSubscriptions.retryDelivery(row.id, eventId)),
    { onSuccess: () => void invalidate(KEY), onError: error => toast.error(error.message) },
  )
  return (
    <Drawer open title={row.label || row.collection_id} onClose={onClose}>
      {details.error && <p role="alert">{details.error.message}</p>}
      {details.data && <>
        <div className={styles.cell}>
          <span className={styles.sub}>{tr('scanIdentity')}</span>
          {details.data.identity ? <div className="u-row u-wrap">
            <span>{details.data.identity_note || tr('identity')}</span>
            <CopyableId value={details.data.identity} label={tr('identityId')} wrap />
          </div> : <span>{tr('scanAsGuest')}</span>}
        </div>
        <p>{t('collectionSubscriptions.foundWorks', { count: details.data.item_count })}</p>
        <p>{t('collectionSubscriptions.newWorks', { count: details.data.new_count })}</p>
        {details.data.scan_error && <p role="alert">{details.data.scan_error.message}</p>}
        {details.data.baseline_at ? <Works items={details.data.items} /> : <p>{tr('waiting')}</p>}
        {details.data.processing.length > 0 && <div className="u-stack">
          <h3>{tr('processing.title')}</h3>
          {details.data.processing.map(work => <div key={work.event_id}>
            <strong>{work.title || work.content_id}</strong>
            <div>{tr(`processing.${work.state === 'done' && work.channel ? 'delivered'
              : work.failed_stage === 'notifying' ? 'deliveryFailed' : work.state}`)}
              {work.channel && ` · ${work.channel}`}
            </div>
            {work.transcription_status === 'no_text' && <p className="u-muted">{tr('processing.noText')}</p>}
            {work.transcription_status === 'skipped_image_album' && <p className="u-muted">{tr('processing.imageAlbum')}</p>}
            {work.transcription_status === 'skipped_article' && <p className="u-muted">{tr('processing.articleSaved')}</p>}
            {work.error && <p className="u-muted">{work.error}</p>}
            <div className="u-row u-wrap">
              {work.download_id && <Link href={`/downloads?id=${encodeURIComponent(work.download_id)}`}>
                {tr('processing.download')}
              </Link>}
              {work.transcription_id && <Link href={`/transcriptions?id=${encodeURIComponent(work.transcription_id)}`}>
                {tr('processing.transcript')}
              </Link>}
              {work.state === 'failed' && work.failed_stage === 'notifying' && (
                <Button size="sm" variant="secondary" loading={retry.isPending && retry.variables === work.event_id}
                  onClick={() => retry.mutate(work.event_id)}>{tr('processing.retry')}</Button>
              )}
            </div>
          </div>)}
        </div>}
      </>}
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
  const [channelsOpen, setChannelsOpen] = useState(false)
  const canManageChannels = useSession().data?.role === 'admin'
  const listing = useApiQuery<Listing>({ key: KEY, path: paths.collectionSubscriptions.list, poll: POLL.normal })
  const rows = listing.data?.items ?? []
  const refresh = () => void invalidate(KEY)
  const onError = (error: Error) => toast.error(error.message)
  const toggle = useApiMutation<Row, Row>(row => apiPatch(paths.collectionSubscriptions.byId(row.id), { enabled: !row.enabled }),
    { onSuccess: refresh, onError })
  const scan = useApiMutation<{ count: number; new_count: number }, Row>(
    row => apiPost(paths.collectionSubscriptions.scan(row.id), undefined, { taskTimeoutMs: 300_000 }),
    { onSettled: refresh, onError },
  )
  const deletion = useApiMutation<{ removed: boolean }, Row>(row => apiDelete(paths.collectionSubscriptions.byId(row.id)), {
    onSuccess: () => { setRemove(null); refresh() }, onError,
  })
  const columns: Column<Row>[] = [
    { id: 'folder', header: tr('folder'), cell: row => <div className={styles.cell}>
      <Button variant="ghost" className={styles.collectionName} onClick={() => setDetails(row)}>
        {row.label || row.collection_id}
      </Button>
      <span className={`${styles.sub} u-truncate`} title={row.identity_note ?? undefined}>
        {row.identity ? t('collectionSubscriptions.scanAsLogin', { name: row.identity_note || `${row.identity.slice(0, 8)}…` })
          : tr('scanAsGuest')}
      </span>
    </div> },
    { id: 'platform', header: tr('platform'), cell: row => tr(row.platform) },
    { id: 'mode', header: tr('modeLabel'), cell: row => tr(`mode.${row.mode}`) },
    { id: 'notification', header: tr('completion'), cell: row => <div>
      {listing.data?.channels.find(channel => channel.id === row.channel_id)?.name ?? tr('channel.off')}
      {Boolean(row.delivery_failures) && <div className="u-xs u-danger">{tr('processing.deliveryFailed')}</div>}
    </div> },
    { id: 'scan', header: tr('scan'), cell: row => (
      <div>
        {row.last_scan_at ? format.relative(row.last_scan_at) : tr('waiting')}
        <div className="u-xs u-muted">{format.duration(row.interval_seconds * 1000)}</div>
        {row.scan_state === 'failed' && <div role="status">{tr('scanFailed')}</div>}
        {RUNNING.includes(row.scan_state ?? '') && <div role="status">{tr('scanning')}</div>}
      </div>
    ) },
    { id: 'works', header: tr('works'), cell: row => row.item_count },
    { id: 'state', header: tr('state'), cell: row => tr(row.enabled ? 'enabled' : 'paused') },
    { id: 'actions', header: tr('actions'), cell: row => (
      <div className="u-row u-wrap">
        <Button size="sm" variant="secondary" loading={scan.isPending && scan.variables?.id === row.id}
          disabled={RUNNING.includes(row.scan_state ?? '')} onClick={() => scan.mutate(row)}>{tr('scanNow')}</Button>
        <Button size="sm" variant="ghost" onClick={() => setEditor(row)}>{tr('edit')}</Button>
        <Button size="sm" variant="ghost" disabled={toggle.isPending} onClick={() => toggle.mutate(row)}>
          {tr(row.enabled ? 'pause' : 'resume')}
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setRemove(row)}>{tr('remove')}</Button>
      </div>
    ) },
  ]
  return (
    <div className="u-page">
      <div className={styles.tiles}>
        <MetricTile label={tr('subscribed')} value={format.number(rows.length)} loading={listing.isLoading} />
        <MetricTile label={tr('enabled')} value={format.number(rows.filter(row => row.enabled).length)} loading={listing.isLoading} />
        <MetricTile label={tr('processing.deliveryFailed')}
          value={format.number(rows.reduce((count, row) => count + (row.delivery_failures ?? 0), 0))}
          loading={listing.isLoading} />
      </div>
      {listing.data && !listing.data.scheduled && <p className="u-muted">{tr('schedulingOff')}</p>}
      {listing.error && <ErrorState error={listing.error} onRetry={() => void listing.refetch()} />}
      <Card title={tr('subscribed')} actions={<div className="u-row u-wrap">
        <Button variant="secondary" disabled={!listing.data} onClick={() => setChannelsOpen(true)}>{tr('channel.entry')}</Button>
        <Button variant="primary" disabled={!listing.data} onClick={() => setEditor('new')}>{tr('subscribe')}</Button>
      </div>}>
        <Select label={tr('platform')} value={platform} options={[
          { value: '', label: tr('all') }, { value: 'douyin', label: tr('douyin') }, { value: 'bilibili', label: tr('bilibili') },
        ]} onChange={event => setPlatform(event.target.value)} />
        <DataTable columns={columns} rows={rows.filter(row => !platform || row.platform === platform)}
          getRowId={row => row.id} loading={listing.isLoading} emptyTitle={tr('empty')} />
      </Card>
      {editor && listing.data && <SubscriptionEditor listing={listing.data} editing={editor === 'new' ? undefined : editor}
        onClose={() => setEditor(null)} onSaved={() => { setEditor(null); refresh() }} />}
      {channelsOpen && listing.data && <ChannelManager channels={listing.data.channels} onRefresh={refresh}
        canManage={canManageChannels} onClose={() => setChannelsOpen(false)} />}
      {details && <SubscriptionDetails row={details} onClose={() => setDetails(null)} />}
      <ConfirmDialog open={Boolean(remove)} title={tr('remove')} description={remove?.label || remove?.collection_id || ''}
        confirmLabel={tr('remove')} onCancel={() => setRemove(null)} danger
        onConfirm={() => { if (remove) deletion.mutate(remove) }} loading={deletion.isPending} />
    </div>
  )
}
