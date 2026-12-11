import { useState, type FormEvent } from 'react'

import { Button, Drawer, EmptyState, Input, Modal, useToast } from '@/components'
import { cn } from '@/lib/cn'

import styles from './prototype.module.css'

export type NotificationChannel = { id: string; name: string; url: string }

export const SAMPLE_CHANNEL: NotificationChannel = {
  id: 'sample-agent',
  name: 'Agent 接收端',
  url: 'http://receiver.example.test/webhook',
}

function parseWebhook(value: string): URL | null {
  if (!/^https?:\/\//i.test(value)) return null
  try {
    const url = new URL(value)
    return url.username || url.password ? null : url
  } catch {
    return null
  }
}

export function ChannelEditor({ channels, editing, onClose, onSave }: {
  channels: NotificationChannel[]
  editing?: NotificationChannel
  onClose: () => void
  onSave: (channel: NotificationChannel) => void
}) {
  const [name, setName] = useState(editing?.name ?? '')
  const [url, setUrl] = useState(editing?.url ?? '')
  const [attempted, setAttempted] = useState(false)
  const trimmedName = name.trim()
  const taken = channels.some(channel => channel.id !== editing?.id && channel.name === trimmedName)
  const nameError = !trimmedName ? '请输入渠道名称。' : taken ? '已有同名渠道。' : undefined
  const parsed = parseWebhook(url.trim())

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setAttempted(true)
    if (nameError || !parsed) return
    const id = editing?.id ?? crypto.getRandomValues(new Uint32Array(4)).join('-')
    onSave({ id, name: trimmedName, url: parsed.href })
  }

  return (
    <Modal open onClose={onClose} title={editing ? '编辑通知渠道' : '添加通知渠道'} footer={<>
      <Button variant="ghost" onClick={onClose}>取消</Button>
      <Button variant="primary" type="submit" form="collection-channel-editor">保存渠道</Button>
    </>}>
      <form id="collection-channel-editor" className="u-stack" onSubmit={submit} noValidate>
        <Input label="渠道名称" value={name} placeholder="例如：视频处理接收端" required
          error={attempted ? nameError : undefined} onChange={event => setName(event.target.value)} />
        <Input label="Webhook 地址" type="url" mono value={url} placeholder="http://receiver.example.test/webhook"
          description="填写接收完成通知的地址。" required
          error={attempted && !parsed ? '请输入完整的 HTTP 或 HTTPS 地址。' : undefined} onChange={event => setUrl(event.target.value)} />
        <p className="u-xs u-muted">本地原型只保存示例配置，测试发送使用模拟结果。</p>
      </form>
    </Modal>
  )
}

export function ChannelManager({ channels, usage, onClose, onSave }: {
  channels: NotificationChannel[]
  usage: ReadonlyMap<string, number>
  onClose: () => void
  onSave: (channel: NotificationChannel) => void
}) {
  const [editor, setEditor] = useState<NotificationChannel | 'new' | null>(null)
  const toast = useToast()

  if (editor) return <ChannelEditor channels={channels} editing={editor === 'new' ? undefined : editor}
    onClose={() => setEditor(null)} onSave={channel => { onSave(channel); setEditor(null) }} />

  return (
    <Drawer open title="收藏通知渠道" description="收藏夹的完成通知使用这里配置的 Webhook。" onClose={onClose}
      footer={<Button variant="primary" onClick={() => setEditor('new')}>添加通知渠道</Button>}>
      <div className="u-stack">
        {channels.length === 0 && <EmptyState title="暂无通知渠道" description="添加后，可在收藏夹订阅里选择。" />}
        {channels.map((channel, index) => (
          <div className={cn('u-row-between u-wrap', index > 0 && styles.rule)} key={channel.id}>
            <div className={styles.summary}>
              <strong>{channel.name}</strong>
              <span className="u-xs u-mono u-muted">{new URL(channel.url).origin}</span>
              <span className="u-xs u-muted">{usage.get(channel.id) ?? 0} 条订阅使用</span>
            </div>
            <div className="u-row">
              <Button size="sm" variant="ghost" aria-label={`编辑渠道 ${channel.name}`} onClick={() => setEditor(channel)}>编辑</Button>
              <Button size="sm" aria-label={`模拟测试 ${channel.name}`} onClick={() => toast.success(`已模拟向「${channel.name}」发送测试通知`)}>模拟测试</Button>
            </div>
          </div>
        ))}
      </div>
    </Drawer>
  )
}
