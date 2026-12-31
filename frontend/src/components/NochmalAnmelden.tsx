/* Unter dem Satz einer Absage, die eine frische Anmeldung verlangt: je Anbieter des Kontos ein kleiner Knopf
 * (`lib/nochmalAnmelden`). Bei jeder anderen Absage nichts. Aus dem gemeinsamen Bausatz, wie in nexnotes; die Kästen
 * unter Sicherheit zeigen ihren selbst (konten 1.5.0).
 */
import { useTranslation } from 'react-i18next'

import { nochmalAnmelden } from '../lib/nochmalAnmelden'
import { Button, Buttons } from '../vendor/nexui'

export function NochmalAnmelden({ grund }: { grund: unknown }) {
  const { t } = useTranslation()
  const wege = nochmalAnmelden(grund, t)
  if (wege.length === 0) return null
  return (
    <div className="mt-2" data-testid="sign-in-again">
      <Buttons>
        {wege.map((weg) => (
          <Button key={weg.key} kind="secondary" icon="LogIn" size="sm" onClick={weg.go}>
            {weg.label}
          </Button>
        ))}
      </Buttons>
    </div>
  )
}
