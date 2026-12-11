import { useRef } from 'react'
import { useTranslation } from 'react-i18next'

import { Card, ExternalIcon, Logo, PageHeader } from '@/components'
import { useApiQuery, useLocalStorageState } from '@/hooks'
import { paths } from '@/lib/endpoints'
import { PROJECT_LICENSE, PROJECT_NOTICE, PROJECT_REPO } from '@/lib/project'

import styles from './About.module.css'

const MAINTAINER = 'LetTTGACO'
const UPSTREAM_REPO = 'https://github.com/Evil0ctal/Douyin_TikTok_Download_API'

interface SystemStatus {
  version: string
}

/** How many taps on the version it takes. Five: enough not to happen by
 *  accident, few enough that somebody who suspects there is something here
 *  finds it on the first try. */
const TAPS_TO_UNLOCK = 5

/**
 * The mark, as it appears at the top of the signing modules.
 *
 * Written as a string rather than as JSX so the eslint rule that bans literal
 * text in markup does not have to decide whether a cat is prose.
 */
const CAT = [
  '　　　　 　　  ＿＿',
  '　　　 　　 ／＞　　フ',
  '　　　 　　| 　_　 _ l',
  '　 　　 　／` ミ＿xノ',
  '　　 　 /　　　 　 |',
  '　　　 /　 ヽ　　 ﾉ',
  '　 　 │　　|　|　|',
  '　／￣|　　 |　|　|',
  '　| (￣ヽ＿_ヽ_)__)',
  '　＼二つ',
].join('\n')

export default function About() {
  const { t } = useTranslation(['console', 'common'])
  const [unlocked, setUnlocked] = useLocalStorageState('about.egg', false)
  // A ref, not state: the count is never rendered, and state here was a bug.
  // React batches the clicks of somebody tapping quickly - which is exactly
  // what a person does when they suspect there is something to find - so every
  // tap in the burst read the same stale zero and the fifth never arrived.
  const taps = useRef(0)

  const system = useApiQuery<SystemStatus>({
    key: ['system', 'status'],
    path: paths.system.status,
  })

  const tapVersion = (): void => {
    if (unlocked) return
    taps.current += 1
    if (taps.current >= TAPS_TO_UNLOCK) setUnlocked(true)
  }

  return (
    <div className="u-page">
      <PageHeader
        title={t('console:about.title')}
        badge={
          system.data?.version ? (
            <button
              type="button"
              className={styles.version}
              onClick={tapVersion}
              title={unlocked ? undefined : t('console:about.egg.hint')}
            >
              <span className="u-mono u-xs u-muted">v{system.data.version}</span>
            </button>
          ) : null
        }
      />

      <Card>
        <div className={styles.identity}>
          <span className={styles.mark}>
            <Logo size={44} />
          </span>
          <div className="u-stack-sm" style={{ minWidth: 0 }}>
            <h2 className={styles.projectName}>{t('common:app.name')}</h2>
            <p className="u-secondary" style={{ margin: 0 }}>
              {t('console:about.tagline')}
            </p>
            <p className="u-xs u-muted" style={{ margin: 0 }}>
              {t('console:about.copyright')}
            </p>
          </div>
        </div>

        <div className={styles.links}>
          <a href={PROJECT_REPO} target="_blank" rel="noreferrer noopener">
            <ExternalIcon size={12} />
            {t('console:about.link.source')}
          </a>
          <a href={UPSTREAM_REPO} target="_blank" rel="noreferrer noopener">
            <ExternalIcon size={12} />
            {t('console:about.link.upstream')}
          </a>
        </div>

        {unlocked ? (
          <div className={styles.egg}>
            <pre className={styles.cat} aria-hidden="true">
              {CAT}
            </pre>
            <p className="u-xs u-secondary" style={{ margin: 0 }}>
              {t('console:about.egg.found')}
            </p>
          </div>
        ) : null}
      </Card>

      <Card title={t('console:about.contact.title')}>
        <dl className={styles.contact}>
          <dt>{t('console:about.contact.maintainer')}</dt>
          <dd>
            <a href={`https://github.com/${MAINTAINER}`} target="_blank" rel="noreferrer noopener">
              <ExternalIcon size={12} />
              {MAINTAINER}
            </a>
          </dd>
          <dt>{t('console:about.contact.issuesLabel')}</dt>
          <dd>
            <a href={`${PROJECT_REPO}/issues`} target="_blank" rel="noreferrer noopener">
              <ExternalIcon size={12} />
              {t('console:about.contact.issuesAction')}
            </a>
          </dd>
        </dl>
      </Card>

      <Card title={t('console:about.licence.title')}>
        <p className="u-secondary" style={{ margin: 0 }}>
          {t('console:about.licence.body')}
        </p>
        <div className={styles.links}>
          <a href={PROJECT_LICENSE} target="_blank" rel="noreferrer noopener">
            <ExternalIcon size={12} />
            {t('console:about.link.license')}
          </a>
          <a href={PROJECT_NOTICE} target="_blank" rel="noreferrer noopener">
            <ExternalIcon size={12} />
            {t('console:about.link.notice')}
          </a>
        </div>
      </Card>

      <Card title={t('console:about.responsibility.title')}>
        <p className="u-secondary" style={{ margin: 0 }}>
          {t('console:about.responsibility.body')}
        </p>
      </Card>
    </div>
  )
}
