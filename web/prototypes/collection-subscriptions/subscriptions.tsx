import { useState, type FormEvent, type KeyboardEvent } from 'react'

import {
  Button, Card, ConfirmDialog, DataTable, Drawer, Field, IdentitySelect, Input, MetricTile, Modal, PageHeader,
  Select, StatusBadge, Switch, useToast, type Column, type IdentitySelectRow,
} from '@/components'
import { LockIcon, RefreshIcon } from '@/components/Icons'
import { useFormatters } from '@/hooks'
import { cn } from '@/lib/cn'
import Watchlist from '@/pages/Watchlist'

import { ChannelEditor, ChannelManager, SAMPLE_CHANNEL, type NotificationChannel } from './channels'
import styles from './prototype.module.css'

type Platform = 'douyin' | 'bilibili'
type Mode = 'watch' | 'download' | 'transcribe'
type Folder = { platform: Platform; id: string; owner: string; name: string; count: number; videos: Array<[string, string]>; private?: boolean }
type Login = IdentitySelectRow & { note: string }
type Settings = { interval: number; mode: Mode; channelId: string | null; loginId?: string }
type Result = { id: string; title: string; mode: Mode; channelId: string | null; webhook: 'off' | 'sent' | 'failed' }
type Subscription = Settings & {
  folder: Folder; enabled: boolean; baselineReady: boolean; lastScan: string | null; result?: Result
}

const PLATFORMS: Record<Platform, string> = { douyin: '抖音', bilibili: 'B 站' }
const MODES: Record<Mode, string> = { watch: '仅监测', download: '自动下载', transcribe: '下载并转录' }
const COMPLETION: Record<Mode, string> = {
  watch: '登记新作品后发送。', download: '媒体文件保存后发送。', transcribe: '转录正文可读取后发送。',
}
const FOLDERS: Folder[] = [
  { platform: 'douyin', id: '00010001', owner: 'demo-studio', name: '我的演示收藏', count: 3, videos: [
    ['给窗边植物做浇水记录', 'https://example.invalid/douyin/video-01'],
    ['用三种颜色设计活动海报', 'https://example.invalid/douyin/video-02'],
    ['整理一周的手帐素材', 'https://example.invalid/douyin/video-03'],
  ] },
  { platform: 'bilibili', id: '00020001', owner: '00020002', name: '示例收藏夹', count: 12, videos: [
    ['用纸板搭一座小桥', 'https://example.invalid/bilibili/video-01'],
    ['从零开始画一个路标', 'https://example.invalid/bilibili/video-02'],
    ['录一段雨天的环境声', 'https://example.invalid/bilibili/video-03'],
    ['练习给静物打侧光', 'https://example.invalid/bilibili/video-04'],
  ] },
]
const STUDIO_LOGIN: Login = {
  id: 'demo-studio-login', note: '创作账号', platform: 'douyin',
  state: 'active', source: 'imported', authenticated: true,
}
const CLIPS_LOGIN: Login = {
  id: 'demo-clips-login', note: '素材账号', platform: 'douyin',
  state: 'active', source: 'imported', authenticated: true,
}
const BILIBILI_LOGIN: Login = {
  id: 'demo-bilibili-login', note: '视频收藏账号', platform: 'bilibili',
  state: 'active', source: 'imported', authenticated: true,
}
const DEMO_LOGINS: Login[] = [STUDIO_LOGIN, CLIPS_LOGIN, BILIBILI_LOGIN]
const ACCOUNT_FOLDERS: Record<string, Folder[]> = {
  [STUDIO_LOGIN.id]: [
    {
      platform: 'douyin', id: 'demo-private-design', owner: '创作账号', name: '产品与设计', count: 3, private: true,
      videos: [
        ['练习手机拍摄的对焦切换', 'https://example.invalid/douyin/private-video-01'],
        ['整理虚构海报的设计稿', 'https://example.invalid/douyin/private-video-02'],
        ['为桌面物品拍一组定格动画', 'https://example.invalid/douyin/private-video-03'],
      ],
    },
    { platform: 'douyin', id: 'demo-private-reading', owner: '创作账号', name: '稍后阅读', count: 0, private: true, videos: [] },
    ...FOLDERS.filter(folder => folder.platform === 'douyin').map(folder => ({ ...folder, owner: '创作账号' })),
  ],
  [CLIPS_LOGIN.id]: [{ platform: 'douyin', id: 'demo-private-clips', owner: CLIPS_LOGIN.note, name: '剪辑参考', count: 0, private: true, videos: [] }],
  [BILIBILI_LOGIN.id]: [
    {
      platform: 'bilibili', id: 'demo-bilibili-private', owner: BILIBILI_LOGIN.note, name: '表演与台词参考', count: 2, private: true,
      videos: [
        ['为木偶短片练习配音', 'https://example.invalid/bilibili/private-video-01'],
        ['一段虚构剧本的对话排练', 'https://example.invalid/bilibili/private-video-02'],
      ],
    },
    ...FOLDERS.filter(folder => folder.platform === 'bilibili').map(folder => ({ ...folder, owner: BILIBILI_LOGIN.note })),
  ],
}
const INITIAL_SETTINGS: Settings = { interval: 21600, mode: 'watch', channelId: null }
const INTERVALS = [900, 3600, 21600, 43200, 86400]
const TABS = [
  { id: 'collections', label: '收藏列表' },
  { id: 'watchlist', label: '关注列表' },
] as const
type Tab = (typeof TABS)[number]['id']
type PlatformFilter = Platform | 'all'

function folderKey(folder: Folder) {
  return `${folder.platform}-${folder.id}`
}

function visibilityLabel(folder: Folder) {
  return folder.private ? '私密收藏夹' : '公开收藏夹'
}

function sampleRows(): Subscription[] {
  const folder = FOLDERS.find(entry => entry.platform === 'bilibili')
  if (!folder) return []
  return [
    {
      folder, interval: 3600, mode: 'transcribe', channelId: SAMPLE_CHANNEL.id,
      enabled: true, baselineReady: true, lastScan: new Date(Date.now() - 8 * 60_000).toISOString(),
      result: { id: 'collection-demo-bilibili-01', title: '示例收藏夹中的新视频（示例）', mode: 'transcribe', channelId: SAMPLE_CHANNEL.id, webhook: 'failed' },
    },
    {
      folder: { platform: 'douyin', id: 'demo-ideas', owner: '演示账号', name: '工具与灵感', count: 0, videos: [] },
      ...INITIAL_SETTINGS, enabled: true, baselineReady: false, lastScan: null,
    },
    {
      folder: { platform: 'bilibili', id: 'demo-notes', owner: '演示账号', name: '系统设计', count: 0, videos: [] },
      ...INITIAL_SETTINGS, mode: 'download', enabled: false, baselineReady: false, lastScan: null,
    },
  ]
}

function findBilibiliFolders(account: string, name: string): Folder[] {
  const owner = account.trim().replace(/^https:\/\/space\.bilibili\.com\/(\d+)(?:[/?#].*)?$/, '$1')
  const folderName = name.trim()
  return FOLDERS.filter(folder => folder.platform === 'bilibili' && folder.owner === owner
    && (!folderName || folder.name === folderName))
}

function SubscriptionForm({ editing, subscribedIds, channels, onSaveChannel, onClose, onSave }: {
  editing?: Subscription; subscribedIds: Set<string>; onClose: () => void;
  channels: NotificationChannel[];
  onSaveChannel: (channel: NotificationChannel) => void;
  onSave: (folder: Folder, settings: Settings) => void;
}) {
  const formatters = useFormatters()
  const [platform, setPlatform] = useState<Platform>(editing?.folder.platform ?? 'douyin')
  const [account, setAccount] = useState('')
  const [name, setName] = useState('')
  const [bilibiliById, setBilibiliById] = useState(false)
  const [folderId, setFolderId] = useState('')
  const [matches, setMatches] = useState<Folder[]>([])
  const [folder, setFolder] = useState<Folder | undefined>(editing?.folder)
  const [settingsOpen, setSettingsOpen] = useState(Boolean(editing))
  const [lookupStatus, setLookupStatus] = useState('')
  const [interval, setInterval] = useState(editing?.interval ?? INITIAL_SETTINGS.interval)
  const [mode, setMode] = useState<Mode>(editing?.mode ?? INITIAL_SETTINGS.mode)
  const [channelId, setChannelId] = useState(editing?.channelId ?? '')
  const [addingChannel, setAddingChannel] = useState(false)
  const [access, setAccess] = useState<'public' | 'login'>('public')
  const [loginId, setLoginId] = useState(editing?.loginId ?? '')
  const douyin = platform === 'douyin'
  const byLogin = access === 'login'
  const login = DEMO_LOGINS.find(item => item.id === loginId)
  const accountFolders = login ? ACCOUNT_FOLDERS[login.id] ?? [] : []
  const availableFolders = byLogin ? accountFolders : matches
  const lookupById = douyin || bilibiliById
  const duplicate = Boolean(folder && !editing && subscribedIds.has(folderKey(folder)))

  function resetLookup() {
    setMatches([])
    setFolder(undefined)
    setLookupStatus('')
  }

  function lookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const id = folderId.trim()
    if (lookupById && !/^\d+$/.test(id)) {
      setLookupStatus('请输入数字收藏夹 ID。')
      return
    }
    const result = lookupById
      ? FOLDERS.filter(item => item.platform === platform && item.id === id)
      : findBilibiliFolders(account, name)
    setMatches(result)
    setFolder(result.length === 1 ? result[0] : undefined)
    setLookupStatus(result.length ? '' : lookupById
      ? '未找到可读的公开收藏夹，请核对收藏夹 ID。'
      : '未找到可读的公开收藏夹，请核对 B 站账号和夹名。')
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!folder) return
    onSave(folder, { interval, mode, channelId: channelId || null, loginId: editing?.loginId ?? (byLogin ? loginId : undefined) })
  }

  const platformPicker = (
    <Select id="collection-platform" label="平台" value={platform} onChange={event => {
      setPlatform(event.target.value as Platform)
      setAccount(''); setName(''); setBilibiliById(false); setFolderId(''); setLoginId(''); resetLookup()
    }}>
      {Object.entries(PLATFORMS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </Select>
  )

  if (addingChannel) return <ChannelEditor channels={channels} onClose={() => setAddingChannel(false)} onSave={channel => {
    onSaveChannel(channel)
    setChannelId(channel.id)
    setAddingChannel(false)
  }} />

  return (
    <Modal open onClose={onClose} title={editing ? '编辑收藏夹订阅' : '订阅收藏夹'}
      description={settingsOpen ? '设置扫描频率，以及发现新作品后的动作。' : '选择要订阅的收藏夹并核对作品。'}
      footer={settingsOpen ? <>
        <Button variant="ghost" onClick={editing ? onClose : () => setSettingsOpen(false)}>{editing ? '取消' : '返回'}</Button>
        <Button key="save-settings" variant="primary" type="submit" form="subscription-settings">{editing ? '保存' : '确认订阅'}</Button>
      </> : <>
        <Button variant="ghost" onClick={onClose}>取消</Button>
        <Button key="choose-settings" variant="primary" disabled={!folder || duplicate} onClick={event => {
          event.preventDefault()
          setSettingsOpen(true)
        }}>下一步</Button>
      </>}>
      {settingsOpen && folder ? (
        <form id="subscription-settings" className="u-stack" onSubmit={save} noValidate>
          <div className={styles.summary}>
            <strong>{folder.name}</strong>
            <span className="u-xs u-muted">{PLATFORMS[folder.platform]} · {folder.owner} · {visibilityLabel(folder)}</span>
            {login && (byLogin || editing?.loginId) && <span className="u-xs u-muted">后续扫描使用「{login.note}」的登录态。</span>}
          </div>
          <div className={styles.formPair}>
            <Field id="subscription-interval" label="扫描间隔">
              <Select autoFocus id="subscription-interval" value={interval} onChange={event => setInterval(Number(event.target.value))}>
                {INTERVALS.map(seconds => <option key={seconds} value={seconds}>{formatters.duration(seconds * 1000)}</option>)}
              </Select>
            </Field>
            <Field id="subscription-mode" label="发现新作品后">
              <Select id="subscription-mode" value={mode} onChange={event => setMode(event.target.value as Mode)}>
                {Object.entries(MODES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </Select>
            </Field>
          </div>
          <div className={cn(styles.rule, 'u-form-row', styles.notificationPicker)}>
            <Select id="subscription-channel" label="完成通知" value={channelId} description={channelId ? COMPLETION[mode] : undefined}
              onChange={event => setChannelId(event.target.value)}>
              <option value="">不发送</option>
              {channels.map(channel => <option key={channel.id} value={channel.id}>{channel.name}</option>)}
            </Select>
            <Button type="button" variant="secondary" onClick={event => {
              event.preventDefault()
              setAddingChannel(true)
            }}>新建渠道</Button>
          </div>
          {!editing && <p className="u-xs u-muted">首次扫描只登记已有作品。下一次扫描开始处理新加入的作品。</p>}
        </form>
      ) : (
        <div className="u-stack">
          <div className={styles.formPair}>
            {platformPicker}
            <Select id="collection-access" label="查找方式" value={access} onChange={event => {
              setAccess(event.target.value as 'public' | 'login')
              resetLookup()
            }}>
              <option value="public">{douyin ? '用公开收藏夹 ID' : '查找公开收藏夹'}</option>
              <option value="login">用登录账号（含私密收藏夹）</option>
            </Select>
          </div>
          {byLogin ? <div className="u-stack-sm">
            <IdentitySelect id="collection-login" label={`${PLATFORMS[platform]}登录身份`} value={loginId}
              identities={DEMO_LOGINS} platform={platform} signedInOnly emptyLabel="选择身份池中的登录身份" onChange={event => {
                setLoginId(event.target.value)
                resetLookup()
              }} />
            {login && accountFolders.length === 0 && <p role="status" className="u-xs u-muted">这个账号还没有收藏夹。</p>}
          </div> : <form className="u-stack-sm" onSubmit={lookup}>
            <Field id={lookupById ? 'collection-id' : 'collection-owner'} label={lookupById ? '收藏夹 ID' : 'UID 或个人空间链接'}>
              {lookupById
                ? <Input id="collection-id" mono inputMode="numeric" value={folderId} placeholder={douyin ? '00010001' : '00020001'}
                  onChange={event => { setFolderId(event.target.value); resetLookup() }} required />
                : <Input id="collection-owner" mono value={account} placeholder="00020002"
                  onChange={event => { setAccount(event.target.value); resetLookup() }} required />}
            </Field>
            {!lookupById && <Field id="collection-name" label="收藏夹名称" showOptional description="留空时列出该账号的公开收藏夹。">
              <Input id="collection-name" value={name} placeholder="示例收藏夹"
                onChange={event => { setName(event.target.value); resetLookup() }} />
            </Field>}
            <div className="u-row u-row-wrap">
              <Button type="submit">查找收藏夹</Button>
              {!douyin && <Button variant="ghost" onClick={() => { setBilibiliById(value => !value); resetLookup() }}>
                {lookupById ? '用账号查找' : '用收藏夹 ID 查找'}
              </Button>}
              <Button variant="ghost" onClick={() => {
                const sample = FOLDERS.find(entry => entry.platform === platform)
                if (!sample) return
                if (lookupById) setFolderId(sample.id)
                else { setAccount(sample.owner); setName('') }
                resetLookup()
              }}>填入示例</Button>
            </div>
          </form>}
          {lookupStatus && <p role="status" className="u-xs u-danger">{lookupStatus}</p>}
          {availableFolders.length > 0 && (
            <div className={cn(styles.rule, 'u-stack-sm')}>
              <Field id="collection-match" label={byLogin ? '收藏夹' : '匹配的公开收藏夹'}>
                <Select id="collection-match" value={folder?.id ?? ''} onChange={event => setFolder(availableFolders.find(item => item.id === event.target.value))}>
                  {byLogin || availableFolders.length > 1 ? <option value="">选择收藏夹</option> : null}
                  {availableFolders.map(item => <option value={item.id} key={item.id}>{item.name}{byLogin ? ` · ${item.private ? '私密' : '公开'}` : ''} · {item.count} 条</option>)}
                </Select>
              </Field>
              {folder && <div className="u-stack-sm">
                <p className="u-xs u-muted">{folder.count === 0 ? '收藏夹暂无作品，可以先订阅。' : folder.videos.length === folder.count ? `全部 ${folder.count} 条作品` : `预览前 ${folder.videos.length} 条 · 共读到 ${folder.count} 条`}</p>
                {folder.videos.length > 0 && <ul className={styles.videoList}>
                  {folder.videos.map(([title, href]) => <li key={href}><a href={href} target="_blank" rel="noreferrer">{title}</a></li>)}
                </ul>}
                {duplicate && <p role="status" className="u-xs u-muted">这个收藏夹已在收藏列表中，可以从对应行编辑。</p>}
              </div>}
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}

function onTabKeyDown(event: KeyboardEvent<HTMLDivElement>) {
  const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
  const current = tabs.findIndex(tab => tab === event.target)
  if (current === -1) return
  const indexByKey: Record<string, number> = {
    ArrowLeft: (current - 1 + tabs.length) % tabs.length,
    ArrowRight: (current + 1) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  }
  const next = indexByKey[event.key]
  if (next === undefined) return
  event.preventDefault()
  tabs[next]?.click()
  tabs[next]?.focus()
}

function SubscriptionPanel({ row, login, channelNames, scanning, onScan, onEdit, onEnable, onRetry, onRemove }: {
  row: Subscription
  login?: Login
  channelNames: ReadonlyMap<string, string>
  scanning: boolean
  onScan: () => void
  onEdit: () => void
  onEnable: (enabled: boolean) => void
  onRetry: () => void
  onRemove: () => void
}) {
  const { folder, result } = row
  const formatters = useFormatters()
  const previewOnly = folder.videos.length < folder.count
  return (
    <div className="u-stack">
      <Card title="订阅设置">
        <dl className={styles.subscriptionSettings}>
          <div><dt>扫描间隔</dt><dd>{formatters.duration(row.interval * 1000)}</dd></div>
          <div><dt>处理方式</dt><dd>{MODES[row.mode]}</dd></div>
          <div><dt>完成通知</dt><dd>{channelNames.get(row.channelId ?? '') ?? '不发送'}</dd></div>
          <div><dt>上次扫描</dt><dd>{row.lastScan ? formatters.relative(row.lastScan) : '等待首次扫描'}</dd></div>
          {login && <div><dt>扫描账号</dt><dd>{login.note}</dd></div>}
        </dl>
        <div className={cn(styles.rule, styles.panelActions, 'u-row-between u-wrap')}>
          <Switch checked={row.enabled} disabled={scanning} label={row.enabled ? '运行中' : '已暂停'}
            onChange={event => onEnable(event.target.checked)} />
          <div className="u-row u-row-wrap">
            <Button size="sm" icon={<RefreshIcon size={12} />} disabled={!row.enabled || scanning} loading={scanning}
              onClick={onScan}>立即扫描</Button>
            <Button size="sm" variant="ghost" onClick={onEdit}>编辑设置</Button>
            <Button size="sm" variant="ghost" disabled={scanning} onClick={onRemove}>移除订阅</Button>
          </div>
        </div>
      </Card>
      <div className="u-stack">
        <Card title="收藏夹作品" description={previewOnly ? `已读到 ${folder.count} 条，示例展示前 ${folder.videos.length} 条` : `共 ${folder.count} 条作品`}>
          {folder.videos.length ? <ul className={styles.videoList}>
            {folder.videos.map(([title, href]) => <li key={href}><a href={href} target="_blank" rel="noreferrer">{title}</a></li>)}
          </ul> : <p className="u-muted">暂无作品。</p>}
        </Card>
        <Card title="处理记录">
          <div className="u-stack">
            <div className="u-row-between u-wrap"><span>首次扫描</span><span className="u-muted">{row.baselineReady ? `已登记 ${folder.count} 条已有作品` : '等待首次扫描'}</span></div>
            {result ? <div className={cn(styles.rule, 'u-stack-sm')}>
              <strong>{result.title}</strong>
              <div className="u-row-between"><span>下载</span>{result.mode === 'watch' ? <span className="u-muted">未开启</span> : <StatusBadge kind="download" value="done" />}</div>
              <div className="u-row-between"><span>转录</span>{result.mode === 'transcribe' ? <StatusBadge kind="transcription" value="done" /> : <span className="u-muted">未开启</span>}</div>
              <div className="u-row-between"><span>Webhook</span><span className={result.webhook === 'failed' ? 'u-danger' : 'u-muted'}>
                {{ off: '未开启', sent: '已送达（模拟）', failed: '投递失败（模拟）' }[result.webhook]}
              </span></div>
              {result.channelId && <div className="u-row-between"><span>渠道</span><span>{channelNames.get(result.channelId)}</span></div>}
              {result.webhook !== 'off' && <p className="u-mono u-xs u-muted">{result.id}</p>}
              {result.webhook === 'failed' && <div><Button size="sm" onClick={onRetry}>重试 Webhook</Button></div>}
            </div> : <p className="u-muted">暂无新作品处理记录。</p>}
          </div>
        </Card>
      </div>
    </div>
  )
}

export function CollectionSubscriptions() {
  const toast = useToast()
  const formatters = useFormatters()
  const [rows, setRows] = useState<Subscription[]>(sampleRows)
  const [channels, setChannels] = useState<NotificationChannel[]>([SAMPLE_CHANNEL])
  const [managingChannels, setManagingChannels] = useState(false)
  const [active, setActive] = useState<Tab>('collections')
  const [platform, setPlatform] = useState<PlatformFilter>('all')
  const [detailId, setDetailId] = useState<string | null>(null)
  const [form, setForm] = useState<'new' | Subscription | null>(null)
  const [remove, setRemove] = useState<Subscription | null>(null)
  const [scanning, setScanning] = useState<string[]>([])
  const visibleRows = platform === 'all' ? rows : rows.filter(row => row.folder.platform === platform)
  const enabledCount = rows.filter(row => row.enabled).length
  const failedCount = rows.filter(row => row.result?.webhook === 'failed').length
  const platformCount = new Set(rows.map(row => row.folder.platform)).size
  const detail = rows.find(row => folderKey(row.folder) === detailId)
  const channelNames = new Map(channels.map(channel => [channel.id, channel.name]))
  const channelUsage = new Map<string, number>()
  for (const { channelId } of rows) {
    if (channelId) channelUsage.set(channelId, (channelUsage.get(channelId) ?? 0) + 1)
  }

  function saveChannel(channel: NotificationChannel) {
    setChannels(current => current.some(item => item.id === channel.id)
      ? current.map(item => item.id === channel.id ? channel : item)
      : [...current, channel])
    toast.success('已保存通知渠道')
  }

  function update(id: string, change: (row: Subscription) => Subscription) {
    setRows(current => current.map(row => folderKey(row.folder) === id ? change(row) : row))
  }

  function scan(row: Subscription) {
    const id = folderKey(row.folder)
    setScanning(current => [...current, id])
    window.setTimeout(() => {
      const result: Result | undefined = row.baselineReady && !row.result
        ? {
          id: `collection-demo-${id}-02`, title: '新收藏的视频（示例）', mode: row.mode,
          channelId: row.channelId, webhook: row.channelId ? 'sent' : 'off',
        }
        : row.result
      update(id, item => ({ ...item, baselineReady: true, lastScan: new Date().toISOString(), result }))
      setScanning(current => current.filter(value => value !== id))
      toast.success(!row.baselineReady ? '首次扫描完成，已登记现有作品' : result === row.result ? '扫描完成，暂时没有新收藏' : '已模拟处理 1 条新收藏')
    }, 350)
  }

  function toggle(row: Subscription, enabled: boolean) {
    update(folderKey(row.folder), item => ({ ...item, enabled }))
  }

  const columns: Array<Column<Subscription>> = [
    {
      id: 'folder', header: '收藏夹', width: '27%', hideable: false, sortValue: row => row.folder.name,
      cell: row => <div className={styles.summary}>
        <button className={styles.folderName} type="button" onClick={() => setDetailId(folderKey(row.folder))}>{row.folder.name}</button>
        <span className="u-xs u-muted">{row.folder.owner}{row.folder.private && <span className={styles.privateLabel}><LockIcon size={12} />私密</span>}</span>
      </div>,
    },
    { id: 'platform', header: '平台', width: '80px', sortValue: row => PLATFORMS[row.folder.platform], cell: row => PLATFORMS[row.folder.platform] },
    { id: 'mode', header: '处理方式', width: '110px', cell: row => MODES[row.mode] },
    {
      id: 'scan', header: '扫描', width: '140px', sortValue: row => row.lastScan,
      cell: row => <div className={styles.summary}>
        <span>{row.lastScan ? formatters.relative(row.lastScan) : '尚未扫描'}</span>
        <span className="u-xs u-muted">每 {formatters.duration(row.interval * 1000)}</span>
      </div>,
    },
    {
      id: 'webhook', header: '完成通知', width: '126px',
      cell: row => <div className={styles.summary}>
        <span className={row.channelId ? undefined : 'u-muted'}>{channelNames.get(row.channelId ?? '') ?? '不发送'}</span>
        {row.result?.webhook === 'failed' && <span className="u-xs u-danger">投递失败</span>}
      </div>,
    },
    {
      id: 'enabled', header: '运行中', width: '94px', hideable: false,
      cell: row => <Switch checked={row.enabled} aria-label={`运行 ${row.folder.name}`} disabled={scanning.includes(folderKey(row.folder))}
        onChange={event => toggle(row, event.target.checked)} />,
    },
    {
      id: 'actions', header: '', cardLabel: '操作', hideable: false, width: '108px',
      cell: row => <div className="u-row">
        <Button size="sm" variant="ghost" aria-label={`编辑 ${row.folder.name}`} onClick={() => setForm(row)}>编辑</Button>
        <Button size="sm" variant="ghost" aria-label={`移除 ${row.folder.name}`} disabled={scanning.includes(folderKey(row.folder))}
          onClick={() => setRemove(row)}>移除</Button>
      </div>,
    },
  ]

  return (
    <section id="collection-subscriptions" className={cn(styles.anchor, 'u-stack')} aria-label="订阅列表">
      <PageHeader title="订阅列表" className={styles.workspaceHeader} />
      <div className="u-row u-row-wrap" role="tablist" aria-label="订阅类型" onKeyDown={onTabKeyDown}>
        {TABS.map(tab => <Button key={tab.id} id={`subscription-tab-${tab.id}`} role="tab" variant={active === tab.id ? 'primary' : 'ghost'}
          aria-selected={active === tab.id} aria-controls={`subscription-panel-${tab.id}`} tabIndex={active === tab.id ? 0 : -1}
          onClick={() => setActive(tab.id)}>{tab.label}</Button>)}
      </div>
      <div role="tabpanel" id="subscription-panel-collections" aria-labelledby="subscription-tab-collections" hidden={active !== 'collections'}>
        <div className="u-page">
          <div className="u-grid-metrics" role="group" aria-label="收藏夹订阅统计">
            <MetricTile label="订阅收藏夹" value={formatters.number(rows.length)} footer={`覆盖 ${formatters.number(platformCount)} 个平台`} />
            <MetricTile label="运行中" value={formatters.number(enabledCount)} footer={`已暂停 ${formatters.number(rows.length - enabledCount)} 个`} />
            <MetricTile label="投递失败" value={formatters.number(failedCount)} tone={failedCount ? 'caution' : 'muted'} footer="可在收藏夹详情重试" />
          </div>
          <Card title="已订阅的收藏夹" flush
            actions={active === 'collections' && <>
              <Button variant="secondary" onClick={() => setManagingChannels(true)}>通知渠道</Button>
              <Button variant="primary" onClick={() => setForm('new')}>订阅收藏夹</Button>
            </>}>
            <DataTable columns={columns} rows={visibleRows} getRowId={row => folderKey(row.folder)} caption="订阅的收藏夹"
              storageKey="collection-subscriptions-demo" emptyTitle={rows.length ? '该平台暂无订阅' : '还没有收藏夹订阅'}
              emptyDescription={rows.length ? '可切换平台查看其他收藏夹。' : '选择一个收藏夹，开始监测新作品。'}
              toolbar={<Select aria-label="平台筛选" value={platform} onChange={event => setPlatform(event.target.value as PlatformFilter)}>
                <option value="all">全部平台</option>
                {Object.entries(PLATFORMS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </Select>} />
          </Card>
        </div>
      </div>
      <div role="tabpanel" id="subscription-panel-watchlist" aria-labelledby="subscription-tab-watchlist" hidden={active !== 'watchlist'}>
        <Watchlist />
      </div>
      <p className="u-xs u-muted">本地交互原型 · 使用示例数据</p>
      {managingChannels && <ChannelManager channels={channels} usage={channelUsage} onSave={saveChannel}
        onClose={() => setManagingChannels(false)} />}
      {detail && !form && !remove && <Drawer open title={detail.folder.name}
        description={`${PLATFORMS[detail.folder.platform]} · ${detail.folder.owner} · ${visibilityLabel(detail.folder)}`} onClose={() => setDetailId(null)}>
        <SubscriptionPanel row={detail} login={DEMO_LOGINS.find(login => login.id === detail.loginId)} channelNames={channelNames} scanning={scanning.includes(folderKey(detail.folder))}
          onScan={() => scan(detail)} onEdit={() => setForm(detail)} onEnable={enabled => toggle(detail, enabled)} onRemove={() => setRemove(detail)}
          onRetry={() => {
            update(folderKey(detail.folder), row => row.result ? { ...row, result: { ...row.result, webhook: 'sent' } } : row)
            toast.success('已模拟重试同一条完成通知')
          }} />
      </Drawer>}
      {form && <SubscriptionForm editing={form === 'new' ? undefined : form} subscribedIds={new Set(rows.map(row => folderKey(row.folder)))}
        channels={channels} onSaveChannel={saveChannel}
        onClose={() => setForm(null)} onSave={(folder, settings) => {
          const id = folderKey(folder)
          if (form === 'new') {
            setRows(current => [...current, { folder, enabled: true, baselineReady: false, lastScan: null, ...settings }])
            setActive('collections')
            if (platform !== 'all' && platform !== folder.platform) setPlatform(folder.platform)
            toast.success('已添加收藏夹订阅')
          } else {
            update(id, row => ({ ...row, ...settings }))
            toast.success('已保存订阅设置')
          }
          setForm(null)
        }} />}
      <ConfirmDialog open={remove !== null} danger title="移除收藏夹订阅"
        description={remove && `移除「${remove.folder.name}」的订阅会停止后续扫描。`}
        confirmLabel="移除订阅" onCancel={() => setRemove(null)} onConfirm={() => {
          if (!remove) return
          const id = folderKey(remove.folder)
          setRows(current => current.filter(row => folderKey(row.folder) !== id))
          setDetailId(null)
          setRemove(null)
          toast.success('已移除收藏夹订阅')
        }} />
    </section>
  )
}
