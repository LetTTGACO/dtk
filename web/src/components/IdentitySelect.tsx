import { useTranslation } from 'react-i18next'

import type { Identity, Platform } from '@/lib/types'

import { Select, type SelectProps } from './Select'

export type IdentitySelectRow = Pick<Identity, 'id' | 'platform' | 'state' | 'source' | 'authenticated' | 'note'>

interface IdentitySelectProps extends Omit<SelectProps, 'children' | 'options'> {
  identities?: readonly IdentitySelectRow[]
  platform?: Platform | null
  signedInOnly?: boolean
  emptyLabel?: string
}

export function IdentitySelect({
  identities = [], platform, signedInOnly = false, emptyLabel, ...props
}: IdentitySelectProps) {
  const { t } = useTranslation(['console', 'common'])
  const rows = identities.filter(row =>
    row.state !== 'retired' && (!platform || row.platform === platform) && (!signedInOnly || row.authenticated),
  )

  return <Select {...props} options={[
    { value: '', label: emptyLabel ?? t('playground.identityAuto') },
    ...rows.map(row => ({
      value: row.id,
      label: [
        ...(row.note ? [row.note] : []),
        // Keep the full ID so the native picker can distinguish similar IDs.
        row.id,
        t(`common:state.identity.${row.state}`, { defaultValue: row.state }),
        row.authenticated
          ? t('playground.identityLoggedIn')
          : t(`identity.source.${row.source}`, { defaultValue: row.source }),
      ].join(' · '),
    })),
  ]} />
}
