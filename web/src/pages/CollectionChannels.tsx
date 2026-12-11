import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { Button, Drawer, Input, Modal, useToast } from '@/components'
import { useApiMutation } from '@/hooks'
import { apiPatch, apiPost } from '@/lib/api'
import { paths } from '@/lib/endpoints'

export type CollectionChannel = { id: string; name: string; origin: string; usage: number }

function ChannelEditor({ current, onClose, onSaved }: {
  current?: CollectionChannel
  onClose: () => void
  onSaved: (channel: CollectionChannel) => void
}) {
  const { t } = useTranslation(['console', 'common'])
  const tr = (key: string) => t(`collectionSubscriptions.channel.${key}`)
  const [name, setName] = useState(current?.name ?? '')
  const [url, setUrl] = useState('')
  const save = useApiMutation(async () => {
    const address = url.trim()
    if (current) {
      await apiPatch(paths.collectionSubscriptions.channel(current.id), {
        name: name.trim(),
        ...(address ? { url: address } : {}),
      })
      return { ...current, name: name.trim() }
    }
    return apiPost<CollectionChannel>(paths.collectionSubscriptions.channels, {
      name: name.trim(),
      url: address,
    })
  }, { onSuccess: onSaved })
  return (
    <Modal open title={tr(current ? 'edit' : 'add')} onClose={onClose} footer={<>
      <Button variant="ghost" onClick={onClose}>{t('common:action.cancel')}</Button>
      <Button variant="primary" type="submit" form="collection-channel-settings" loading={save.isPending}>
        {t('common:action.save')}
      </Button>
    </>}>
      <form id="collection-channel-settings" className="u-stack" onSubmit={event => {
        event.preventDefault()
        save.mutate()
      }}>
        <Input label={tr('name')} value={name} required maxLength={120}
          onChange={event => setName(event.target.value)} />
        <Input label={tr('address')} value={url} type="url" required={!current} maxLength={4096}
          description={tr(current ? 'replaceHint' : 'addressHint')}
          onChange={event => setUrl(event.target.value)} />
        {save.error && <p role="alert">{save.error.message}</p>}
      </form>
    </Modal>
  )
}

export function ChannelManager({ channels, canManage, onRefresh, onClose }: {
  channels: CollectionChannel[]
  canManage: boolean
  onRefresh: () => void
  onClose: () => void
}) {
  const { t } = useTranslation('console')
  const tr = (key: string) => t(`collectionSubscriptions.channel.${key}`)
  const toast = useToast()
  const [editor, setEditor] = useState<CollectionChannel | 'new' | null>(null)
  const test = useApiMutation<{ delivered: boolean }, string>(
    id => apiPost(paths.collectionSubscriptions.testChannel(id)),
    { onSuccess: () => toast.success(tr('testSent')), onError: error => toast.error(error.message) },
  )
  if (editor) {
    return <ChannelEditor current={editor === 'new' ? undefined : editor} onClose={() => setEditor(null)}
      onSaved={() => { onRefresh(); setEditor(null) }} />
  }
  return (
    <Drawer open title={tr('title')} description={tr('description')} onClose={onClose}
      footer={canManage ? <Button variant="primary" onClick={() => setEditor('new')}>{tr('add')}</Button> : undefined}>
      <div className="u-stack">
        {!channels.length && <p className="u-muted">{tr('empty')}</p>}
        {channels.map(channel => (
          <div key={channel.id} className="u-row-between u-wrap">
            <div>
              <strong>{channel.name}</strong>
              <div className="u-mono u-xs u-muted">{channel.origin}</div>
              <div className="u-xs u-muted">
                {t('collectionSubscriptions.channel.usage', { count: channel.usage })}
              </div>
            </div>
            {canManage && <div className="u-row u-wrap">
              <Button variant="ghost" size="sm" onClick={() => setEditor(channel)}>{tr('edit')}</Button>
              <Button variant="secondary" size="sm" loading={test.isPending && test.variables === channel.id}
                disabled={test.isPending && test.variables !== channel.id}
                onClick={() => test.mutate(channel.id)}>{tr('test')}</Button>
            </div>}
          </div>
        ))}
      </div>
    </Drawer>
  )
}
