import { useMemo, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import {
  AlertIcon,
  Button,
  Card,
  CheckIcon,
  CopyableId,
  DataTable,
  ErrorState,
  MetricTile,
  PageHeader,
  RefreshIcon,
  ServerIcon,
  Skeleton,
  StatusBadge,
  type Column,
} from '@/components'
import { useApiQuery, useFormatters, useInvalidate } from '@/hooks'
import { paths } from '@/lib/endpoints'
import { POLL } from '@/lib/query'

/**
 * Instance status.
 *
 * Two things here are not decoration. The Chromium major and the wreq profile
 * major sit side by side because a drift between them is the failure mode doc 04
 * warns about: signatures keep being produced, they just stop matching what the
 * platform expects, and nothing else on the console would show it.
 */

const STATUS_KEY = ['system', 'status'] as const

interface RawComponent {
  ok?: boolean | null
  configured?: boolean | null
  latency_ms?: number | null
  error?: string | null
  detail?: string | null
  /** Why a configured component is not ok, as a code; see DETAIL_CODES. */
  detail_code?: string | null
  warm_contexts?: number | null
  chromium_major?: number | null
  wreq_profile_major?: number | null
}

interface SystemStatusResponse {
  version: string
  commit?: string | null
  uptime_seconds: number
  settings_version?: number | null
  components: Record<string, RawComponent>
  pool?: Record<string, unknown> | null
  storage?: Record<string, unknown> | null
}

interface ComponentRow {
  name: string
  health: 'healthy' | 'unhealthy' | 'unknown'
  latencyMs: number | null
  /** Whatever the server said, verbatim; it is already in the request's language. */
  detail: string | null
  /** Why it is not ok, when the server said so as a code rather than in words. */
  detailCode: string | null
  /** Absent rather than broken, and the only part of the cell the console phrases. */
  notConfigured: boolean
  warmContexts: number | null
}

/**
 * The codes the status route sends for a component that is configured and not
 * ok (browser-rpc and the sidecars in src/dtk/ops/sidecars.py). A code this
 * build has no copy for is shown as it came.
 */
const DETAIL_CODES: ReadonlySet<string> = new Set(['unreachable', 'timeout', 'degraded'])

/**
 * The compose profile behind each optional component, so "not configured"
 * can say what would configure it. The two sidecars arrived with nowhere on
 * the console to show whether they answered, and an operator found out from
 * the first download that failed.
 */
const PROFILES: Readonly<Record<string, string>> = {
  browser_rpc: 'browser',
  downloader: 'downloader',
  transcriber: 'transcriber',
}

interface StorageRow {
  table: string
  rows: number
}

function toComponentRows(components: Record<string, RawComponent>): ComponentRow[] {
  return Object.entries(components).map(([name, raw]) => ({
    name,
    health:
      raw.ok === true
        ? 'healthy'
        : raw.ok === false
          ? 'unhealthy'
          : // A component that reports "configured: false" is absent, not broken.
            'unknown',
    latencyMs: typeof raw.latency_ms === 'number' ? raw.latency_ms : null,
    detail: raw.error ?? raw.detail ?? null,
    detailCode: raw.detail_code ?? null,
    notConfigured: raw.configured === false,
    warmContexts: typeof raw.warm_contexts === 'number' ? raw.warm_contexts : null,
  }))
}

function toStorageRows(storage: Record<string, unknown> | null | undefined): StorageRow[] {
  if (!storage) return []
  const found: StorageRow[] = []
  const nested = storage['rows']
  if (nested && typeof nested === 'object') {
    for (const [table, value] of Object.entries(nested as Record<string, unknown>)) {
      if (typeof value === 'number') found.push({ table, rows: value })
    }
  }
  // The flat shape from doc 15's example: request_log_rows beside db_size_bytes.
  for (const [key, value] of Object.entries(storage)) {
    if (key.endsWith('_rows') && typeof value === 'number') {
      found.push({ table: key.replace(/_rows$/, ''), rows: value })
    }
  }
  if (typeof storage['identities'] === 'number') {
    found.push({ table: 'identities', rows: storage['identities'] })
  }
  const unique = new Map<string, StorageRow>()
  for (const row of found) unique.set(row.table, row)
  return [...unique.values()].sort((a, b) => b.rows - a.rows)
}

function activeIdentities(pool: Record<string, unknown> | null | undefined): number | null {
  if (!pool) return null
  const total = pool['total_active']
  if (typeof total === 'number') return total
  const active = pool['active']
  if (typeof active === 'number') return active
  let sum: number | null = null
  for (const value of Object.values(pool)) {
    if (value && typeof value === 'object') {
      const perState = (value as Record<string, unknown>)['active']
      if (typeof perState === 'number') sum = (sum ?? 0) + perState
    }
  }
  return sum
}

function majorOf(components: Record<string, RawComponent>, field: keyof RawComponent): number | null {
  for (const component of Object.values(components)) {
    const value = component[field]
    if (typeof value === 'number') return value
  }
  return null
}

function Banner({
  tone,
  icon,
  children,
}: {
  tone: 'accent' | 'caution' | 'success'
  icon: ReactNode
  children: ReactNode
}) {
  const border = tone === 'accent' ? 'var(--border)' : `var(--${tone})`
  return (
    <div
      style={{
        display: 'flex',
        gap: 'var(--space-2)',
        padding: 'var(--space-3)',
        borderRadius: 'var(--radius)',
        border: `1px solid ${border}`,
        background: tone === 'accent' ? 'var(--accent-subtle)' : 'transparent',
        color: 'var(--text-secondary)',
        fontSize: 'var(--text-sm)',
        lineHeight: 'var(--leading-sm)',
      }}
    >
      <span style={{ color: `var(--${tone})`, flex: '0 0 auto', marginTop: '2px' }}>{icon}</span>
      <div style={{ minWidth: 0 }}>{children}</div>
    </div>
  )
}

function VersionCell({ label, value }: { label: ReactNode; value: ReactNode }) {
  return (
    <div
      style={{
        flex: '1 1 160px',
        minWidth: 0,
        padding: 'var(--space-3)',
        border: '1px solid var(--border-subtle)',
        borderRadius: 'var(--radius)',
        background: 'var(--bg-inset)',
      }}
    >
      <div className="u-xs u-muted">{label}</div>
      <div
        className="u-mono"
        style={{ fontSize: 'var(--text-xl)', lineHeight: 'var(--leading-xl)', color: 'var(--text)' }}
      >
        {value}
      </div>
    </div>
  )
}

export default function System() {
  const { t } = useTranslation(['console', 'common'])
  const formatters = useFormatters()
  const invalidate = useInvalidate()

  const status = useApiQuery<SystemStatusResponse>({
    key: STATUS_KEY,
    path: paths.system.status,
    poll: POLL.normal,
  })

  const components = useMemo(
    () => toComponentRows(status.data?.components ?? {}),
    [status.data],
  )
  const storageRows = useMemo(() => toStorageRows(status.data?.storage), [status.data])

  const chromiumMajor = majorOf(status.data?.components ?? {}, 'chromium_major')
  const wreqMajor = majorOf(status.data?.components ?? {}, 'wreq_profile_major')
  const drift = chromiumMajor !== null && wreqMajor !== null && chromiumMajor !== wreqMajor

  const componentColumns: Array<Column<ComponentRow>> = [
    {
      id: 'name',
      header: t('system.column.component'),
      mono: true,
      cell: (row) => row.name,
      sortValue: (row) => row.name,
    },
    {
      id: 'health',
      header: t('system.column.health'),
      cell: (row) => <StatusBadge kind="health" value={row.health} />,
      sortValue: (row) => row.health,
      width: '150px',
    },
    {
      id: 'latency',
      header: t('system.column.latency'),
      align: 'right',
      mono: true,
      cell: (row) => (row.latencyMs === null ? <span className="u-muted">—</span> : formatters.latency(row.latencyMs)),
      sortValue: (row) => row.latencyMs,
      width: '130px',
    },
    {
      id: 'detail',
      header: t('system.column.detail'),
      cell: (row) =>
        row.warmContexts !== null ? (
          <span className="u-secondary">{t('system.warmContexts', { count: row.warmContexts })}</span>
        ) : row.detail ? (
          <span className="u-mono u-muted">{row.detail}</span>
        ) : row.detailCode ? (
          DETAIL_CODES.has(row.detailCode) ? (
            <span className="u-secondary">{t(`system.detailCode.${row.detailCode}`)}</span>
          ) : (
            <span className="u-mono u-muted">{row.detailCode}</span>
          )
        ) : row.notConfigured ? (
          <span className="u-muted">
            {PROFILES[row.name]
              ? t('system.notConfiguredProfile', { profile: PROFILES[row.name] })
              : t('system.notConfigured')}
          </span>
        ) : (
          <span className="u-muted">—</span>
        ),
    },
  ]

  const storageColumns: Array<Column<StorageRow>> = [
    {
      id: 'table',
      header: t('system.column.table'),
      mono: true,
      cell: (row) => row.table,
      sortValue: (row) => row.table,
    },
    {
      id: 'rows',
      header: t('system.column.rows'),
      align: 'right',
      mono: true,
      cell: (row) => formatters.number(row.rows),
      sortValue: (row) => row.rows,
      width: '160px',
    },
    {
      id: 'compact',
      header: t('system.column.rowsCompact'),
      align: 'right',
      mono: true,
      cell: (row) => formatters.compact(row.rows),
      width: '140px',
      hideOnMobile: true,
    },
  ]

  const dbSize = (() => {
    const value = status.data?.storage?.['db_size_bytes']
    return typeof value === 'number' ? value : null
  })()

  return (
    <div className="u-page">
      <PageHeader
        title={t('page.system.title')}
        description={t('page.system.description')}
        badge={
          status.data ? (
            <span className="u-row u-xs u-muted" style={{ gap: 'var(--space-2)' }}>
              <span className="u-mono">{status.data.version}</span>
              {status.data.commit ? <CopyableId value={status.data.commit} /> : null}
            </span>
          ) : null
        }
        actions={
          <Button
            variant="secondary"
            size="sm"
            icon={<RefreshIcon />}
            loading={status.isFetching && !status.isLoading}
            onClick={() => {
              void invalidate(STATUS_KEY)
            }}
          >
            {t('common:action.refresh')}
          </Button>
        }
      />

      {status.isError ? (
        <Card>
          <ErrorState
            error={status.error}
            onRetry={() => {
              void status.refetch()
            }}
          />
        </Card>
      ) : (
        <>
          <div className="u-grid-metrics">
            <MetricTile
              label={t('system.metric.version')}
              value={status.isLoading ? '' : status.data?.version}
              loading={status.isLoading}
              footer={
                <span className="u-xs u-muted">
                  {status.data?.settings_version === null || status.data?.settings_version === undefined
                    ? null
                    : t('system.metric.settingsVersion', { version: status.data.settings_version })}
                </span>
              }
            />
            <MetricTile
              label={t('system.metric.uptime')}
              value={status.isLoading ? '' : formatters.duration((status.data?.uptime_seconds ?? 0) * 1000)}
              loading={status.isLoading}
            />
            <MetricTile
              label={t('system.metric.activeIdentities')}
              value={status.isLoading ? '' : formatters.number(activeIdentities(status.data?.pool))}
              loading={status.isLoading}
            />
            <MetricTile
              label={t('system.metric.dbSize')}
              value={status.isLoading ? '' : formatters.bytes(dbSize)}
              loading={status.isLoading}
            />
          </div>

          <Card
            title={t('system.components.title')}
            description={t('system.components.description')}
            flush
          >
            <DataTable
              columns={componentColumns}
              rows={components}
              getRowId={(row) => row.name}
              loading={status.isLoading}
              storageKey="system-components"
              flashValue={(row) => row.health}
              emptyTitle={t('system.components.emptyTitle')}
              emptyDescription={t('system.components.emptyDescription')}
              caption={t('system.components.title')}
            />
          </Card>

          <Card title={t('system.drift.title')} description={t('system.drift.description')}>
            <div className="u-stack">
              <div className="u-row u-wrap" style={{ gap: 'var(--space-3)', alignItems: 'stretch' }}>
                <VersionCell
                  label={t('system.drift.chromium')}
                  value={
                    status.isLoading ? (
                      <Skeleton width={48} height={22} />
                    ) : chromiumMajor === null ? (
                      <span className="u-muted">—</span>
                    ) : (
                      chromiumMajor
                    )
                  }
                />
                <VersionCell
                  label={t('system.drift.wreq')}
                  value={
                    status.isLoading ? (
                      <Skeleton width={48} height={22} />
                    ) : wreqMajor === null ? (
                      <span className="u-muted">—</span>
                    ) : (
                      wreqMajor
                    )
                  }
                />
              </div>
              {status.isLoading ? null : drift ? (
                <Banner tone="caution" icon={<AlertIcon size={14} />}>
                  {t('system.drift.warning', { chromium: chromiumMajor, wreq: wreqMajor })}
                </Banner>
              ) : chromiumMajor === null || wreqMajor === null ? (
                <Banner tone="accent" icon={<ServerIcon size={14} />}>
                  {/* Name the half that is missing. One message covering both
                      blamed browser-rpc for a gap that was on the wreq side,
                      while the row above it displayed the Chromium major
                      browser-rpc had just reported. */}
                  {t(
                    chromiumMajor === null
                      ? 'system.drift.unknownChromium'
                      : 'system.drift.unknownWreq',
                  )}
                </Banner>
              ) : (
                <Banner tone="success" icon={<CheckIcon size={14} />}>
                  {t('system.drift.aligned', { major: chromiumMajor })}
                </Banner>
              )}
            </div>
          </Card>

          <Card
            title={t('system.storage.title')}
            description={t('system.storage.description', { size: formatters.bytes(dbSize) })}
            flush
          >
            <DataTable
              columns={storageColumns}
              rows={storageRows}
              getRowId={(row) => row.table}
              loading={status.isLoading}
              storageKey="system-storage"
              defaultSort={{ columnId: 'rows', direction: 'desc' }}
              emptyTitle={t('system.storage.emptyTitle')}
              emptyDescription={t('system.storage.emptyDescription')}
              caption={t('system.storage.title')}
            />
          </Card>
        </>
      )}
    </div>
  )
}
