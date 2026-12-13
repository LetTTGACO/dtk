import { useTranslation } from 'react-i18next'
import { Link } from 'wouter'
import {
  useToast,
  Button,
  Checkbox,
  CopyableId,
  ErrorState,
  AlertIcon,
  CheckIcon,
  ClockIcon,
  MinusIcon,
  RefreshIcon,
} from '@/components'
import { useApiMutation, useApiQuery, useFormatters, useInvalidate } from '@/hooks'
import { apiPost } from '@/lib/api'
import { paths } from '@/lib/endpoints'
import { POLL } from '@/lib/query'
import styles from './CollectionActivity.module.css'

export type Delivery = {
  id: string
  subscription_id: string
  state: 'pending' | 'sending' | 'retrying' | 'delivered' | 'failed' | 'cancelled'
  attempts: number
  http_status: number | null
  error: string | null
  updated_at: string
  next_attempt_at: string | null
  retryable?: boolean
}
export type Processing = {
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
  legacy_retryable: boolean
  mode: 'watch' | 'download' | 'transcribe'
  folder_id: string
  folder_name: string
  created_at: string
  ready_at: string | null
  deliveries: Delivery[]
}

export function DeliveryBadge({ state }: { state: Delivery['state'] }) {
  const { t } = useTranslation('console')
  const Icon =
    state === 'failed'
      ? AlertIcon
      : state === 'delivered'
        ? CheckIcon
        : state === 'cancelled'
          ? MinusIcon
          : ClockIcon
  return (
    <span className={styles.badge} data-state={state}>
      <Icon size={13} />
      {t(`collectionSubscriptions.dot.${state}`)}
    </span>
  )
}

function deliveryStatus(work: Processing) {
  return (['failed', 'sending', 'retrying', 'pending', 'cancelled', 'delivered'] as const).find((s) =>
    work.deliveries.some((d) => d.state === s),
  )
}

function materialLabel(work: Processing) {
  if (!work.ready_at) return 'processing.' + work.state
  if (work.transcription_status === 'skipped_article') return 'processing.articleSaved'
  if (work.transcription_status === 'skipped_image_album') return 'processing.imageAlbum'
  if (work.transcription_status === 'no_text') return 'processing.noText'
  return work.mode === 'watch' ? 'dot.found' : work.mode === 'download' ? 'dot.downloaded' : 'dot.transcribed'
}

export function History({ records, global = false }: { records: Processing[]; global?: boolean }) {
  const { t } = useTranslation('console')
  const tr = (key: string) => t(`collectionSubscriptions.${key}`)
  const format = useFormatters()
  const toast = useToast()
  const invalidate = useInvalidate()
  const retry = useApiMutation<unknown, { work: Processing; delivery?: Delivery }>(
    ({ work, delivery }) =>
      apiPost(
        delivery
          ? paths.collectionSubscriptions.retryMcp(work.folder_id, delivery.id)
          : paths.collectionSubscriptions.retryDelivery(work.folder_id, work.event_id),
      ),
    {
      onSuccess: () => {
        void invalidate(['admin', 'collection-subscriptions'])
        toast.success(tr('dot.queued'))
      },
      onError: (e) => toast.error(e.message),
    },
  )
  if (!records.length) return <p className="u-muted">{tr('dot.empty')}</p>
  return (
    <div className={styles.history}>
      <div className={styles.head}>
        <span>{tr('dot.work')}</span>
        <span>{tr('dot.material')}</span>
        <span>{tr('dot.result')}</span>
      </div>
      {records.map((work, i) => {
        const state = deliveryStatus(work)
        const previous = work.channel && work.failed_stage === 'notifying'
        return (
          <details key={work.event_id} open={(i === 0 && !global) || undefined} className={styles.record}>
            <summary>
              <span className={styles.work}>
                <strong>{work.title || work.content_id}</strong>
                <span className="u-muted u-xs">
                  {global && work.folder_name + ' · '}
                  {format.relative(work.ready_at || work.created_at)}
                </span>
              </span>
              <span>{tr(materialLabel(work))}</span>
              <span>
                {state ? (
                  <DeliveryBadge state={state} />
                ) : work.channel ? (
                  tr(
                    previous
                      ? 'processing.deliveryFailed'
                      : work.state === 'done'
                        ? 'processing.delivered'
                        : work.state === 'notifying'
                          ? 'processing.notifying'
                          : 'dot.missing',
                  )
                ) : (
                  tr(work.ready_at ? 'dot.noMatch' : 'dot.missing')
                )}
              </span>
            </summary>
            <div className={styles.info}>
              <div className="u-row u-row-wrap u-xs u-muted">
                <span>{format.dateTime(work.ready_at || work.created_at)}</span>
                <CopyableId value={work.event_id} label={tr('dot.event')} wrap />
              </div>
              {work.error && <p className="u-danger">{work.error}</p>}
              {(work.download_id || work.transcription_id || work.legacy_retryable) && (
                <div className="u-row u-row-wrap">
                  {work.download_id && (
                    <Link href={`/downloads?id=${encodeURIComponent(work.download_id)}`}>
                      {tr('processing.download')}
                    </Link>
                  )}
                  {work.transcription_id && (
                    <Link href={`/transcriptions?id=${encodeURIComponent(work.transcription_id)}`}>
                      {tr('processing.transcript')}
                    </Link>
                  )}
                  {work.legacy_retryable && (
                    <Button size="sm" disabled={retry.isPending} onClick={() => retry.mutate({ work })}>
                      {tr('processing.retry')}
                    </Button>
                  )}
                </div>
              )}
              {work.deliveries.map((d) => (
                <div className={styles.receiver} key={d.id}>
                  <div className="u-row u-row-between u-row-wrap">
                    <CopyableId value={d.subscription_id} label={tr('dot.receivers')} wrap />
                    <DeliveryBadge state={d.state} />
                  </div>
                  <div className="u-row u-row-wrap u-xs u-muted">
                    <span>{format.dateTime(d.updated_at)}</span>
                    {d.attempts > 0 && (
                      <span>{t('collectionSubscriptions.dot.attempts', { count: d.attempts })}</span>
                    )}
                    {d.http_status && <code>HTTP {d.http_status}</code>}
                    {d.error && !d.http_status && <span>{d.error}</span>}
                    {d.next_attempt_at && (
                      <span>
                        {t('collectionSubscriptions.dot.next', { time: format.dateTime(d.next_attempt_at) })}
                      </span>
                    )}
                    {d.retryable && (
                      <Button
                        size="sm"
                        icon={<RefreshIcon />}
                        disabled={retry.isPending}
                        loading={retry.isPending && retry.variables?.delivery?.id === d.id}
                        onClick={() => retry.mutate({ work, delivery: d })}
                      >
                        {tr('dot.retry')}
                      </Button>
                    )}
                    {d.state === 'failed' && !d.retryable && <span>{tr('dot.inactive')}</span>}
                  </div>
                </div>
              ))}
              {work.deliveries.length > 0 && <p className="u-xs u-muted">{tr('dot.received')}</p>}
            </div>
          </details>
        )
      })}
    </div>
  )
}

export function Activity({
  search,
  platform,
  failed,
  onFailed,
  offset,
  setOffset,
}: {
  search: string
  platform: string
  failed: boolean
  onFailed: (v: boolean) => void
  offset: number
  setOffset: (n: number) => void
}) {
  const { t } = useTranslation('console')
  const query = useApiQuery<{ items: Processing[] }>({
    key: ['admin', 'collection-subscriptions', 'activity', search, platform, failed, offset],
    path: paths.collectionSubscriptions.activity,
    params: { search, platform: platform || undefined, failed, offset },
    poll: POLL.normal,
  })
  return (
    <div className="u-stack">
      <Checkbox
        checked={failed}
        onChange={() => onFailed(!failed)}
        label={t('collectionSubscriptions.dot.failures')}
      />
      {query.error && <ErrorState error={query.error} onRetry={() => void query.refetch()} />}
      {query.data && <History records={query.data.items} global />}
      {(offset > 0 || query.data?.items.length === 50) && (
        <div className="u-row">
          <Button disabled={offset === 0} onClick={() => setOffset(offset - 50)}>
            {t('collectionSubscriptions.dot.prevPage')}
          </Button>
          <Button disabled={query.data?.items.length !== 50} onClick={() => setOffset(offset + 50)}>
            {t('collectionSubscriptions.dot.nextPage')}
          </Button>
        </div>
      )}
    </div>
  )
}
