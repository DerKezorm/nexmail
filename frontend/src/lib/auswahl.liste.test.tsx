// @vitest-environment jsdom
/** Issue #36 (04.12.2026): Mit Strg-Klick gesammelt, die zuletzt normal angeklickte Mail sah gewählt aus, gehörte aber
 * nicht zur Auswahl; der Zähler zählte eine weniger, und Entf ließ sie stehen. Geprüft mit der echten Liste, echten
 * Klicks mit `ctrlKey`/`shiftKey` und der Regel, die `App` nimmt (`wahlNach`). Die Frage ist immer dieselbe: **Was
 * gewählt aussieht, ist das, worauf Entf wirkt** (`betroffene` in `App`: die Mehrfachauswahl, sonst die offene Mail). */
import { act, useEffect, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k: string) => k, i18n: { language: "de" } }),
}));

import { Nachrichtenliste } from "../components/Nachrichtenliste";
import type { Konto, Nachricht } from "../daten/typen";
import { wahlNach, type Wahlstand } from "./auswahl";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const KONTO: Konto = {
  id: "k1",
  anzeigename: "Arbeit",
  adresse: "a@example.com",
  farbe: 1,
  tags: [],
};

function mail(id: string): Nachricht {
  return {
    id,
    kontoId: "k1",
    ordnerId: "1",
    von: { name: `Absender ${id}`, adresse: `${id}@example.com` },
    an: [],
    betreff: `Betreff ${id}`,
    anreisser: "",
    koerper: "",
    datum: "2026-12-04T10:00:00Z",
    gelesen: true,
    markiert: false,
    beantwortet: false,
    anhaenge: [],
    hatFremdbilder: false,
    schlagworte: [],
  };
}

const MAILS = ["a", "b", "c", "d", "e"].map(mail);

let box: HTMLDivElement;
let root: Root;
let stand: Wahlstand;

function Probe({
  auswahlmodus = false,
  anfang = { gewaehlt: null, mehrfach: [] },
}: {
  auswahlmodus?: boolean;
  anfang?: Wahlstand;
}) {
  const [s, setS] = useState<Wahlstand>(anfang);
  useEffect(() => {
    stand = s;
  });
  return (
    <Nachrichtenliste
      nachrichten={MAILS}
      konten={[KONTO]}
      gewaehlt={s.gewaehlt}
      mehrfach={s.mehrfach}
      aufWahl={(id, strg, umschalt) =>
        setS((alt) =>
          wahlNach(
            alt,
            id,
            strg,
            umschalt,
            MAILS.map((m) => m.id),
            auswahlmodus,
          ),
        )
      }
      postfachZeigen={false}
      titel="Posteingang"
      aufKontext={() => {}}
      auswahlmodus={auswahlmodus}
    />
  );
}

function zeile(id: string): HTMLButtonElement {
  const z = [...box.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
    b.textContent?.includes(`Betreff ${id}`),
  );
  if (!z) throw new Error(`Zeile ${id} fehlt`);
  return z;
}

function klick(
  id: string,
  mit: { ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean } = {},
) {
  act(() => {
    zeile(id).dispatchEvent(
      new MouseEvent("click", { bubbles: true, cancelable: true, ...mit }),
    );
  });
}

/** Welche Zeilen in der Farbe der Auswahl stehen. */
function siehtGewaehltAus(): string[] {
  return MAILS.map((m) => m.id).filter((id) =>
    /bg-accent-soft|ring-accent-line/.test(zeile(id).className),
  );
}

/** Worauf Entf wirkt, wie `betroffene()` in `App`. */
function entfTrifft(): string[] {
  if (stand.mehrfach.length > 0) return [...stand.mehrfach].sort();
  return stand.gewaehlt ? [stand.gewaehlt] : [];
}

beforeEach(() => {
  box = document.createElement("div");
  document.body.append(box);
  root = createRoot(box);
  act(() => root.render(<Probe />));
});

afterEach(() => {
  act(() => root.unmount());
  box.remove();
});

describe("Strg-Klick in der Liste (Issue #36)", () => {
  it("der gemeldete Fall: A klicken, B und C mit Strg dazu, Entf trifft alle drei", () => {
    klick("a");
    klick("b", { ctrlKey: true });
    klick("c", { ctrlKey: true });

    expect(stand.mehrfach).toEqual(["a", "b", "c"]);
    expect(siehtGewaehltAus()).toEqual(["a", "b", "c"]);
    expect(entfTrifft()).toEqual(["a", "b", "c"]);
  });

  it("am Mac mit Cmd genauso", () => {
    klick("a");
    klick("d", { metaKey: true });
    expect(entfTrifft()).toEqual(["a", "d"]);
    expect(siehtGewaehltAus()).toEqual(["a", "d"]);
  });

  it("die offene Mail mit Strg herausgenommen sieht nicht mehr gewählt aus", () => {
    klick("a");
    klick("b", { ctrlKey: true });
    klick("a", { ctrlKey: true });

    expect(entfTrifft()).toEqual(["b"]);
    expect(siehtGewaehltAus()).toEqual(["b"]);
    // Sie bleibt offen und trägt die leise Marke, nicht die Farbe der Auswahl.
    expect(stand.gewaehlt).toBe("a");
    expect(zeile("a").getAttribute("aria-current")).toBe("true");
    expect(zeile("a").className).toContain("bg-surface-2");
  });

  it("Umschalt-Klick bleibt, wie er war", () => {
    klick("b");
    klick("d", { shiftKey: true });
    expect(entfTrifft()).toEqual(["b", "c", "d"]);
    expect(siehtGewaehltAus()).toEqual(["b", "c", "d"]);
  });

  it("Umschalt nach Strg-Klicks zählt ab dem letzten Klick, wie Outlook (20.12.2026)", () => {
    klick("a");
    klick("c", { ctrlKey: true });
    klick("b", { shiftKey: true });
    // Ab a wären es a, b; ab dem letzten Klick (c) sind es b, c.
    expect(entfTrifft()).toEqual(["b", "c"]);
    expect(siehtGewaehltAus()).toEqual(["b", "c"]);
    // Ein zweiter Umschalt-Klick zählt vom selben Anker.
    klick("e", { shiftKey: true });
    expect(entfTrifft()).toEqual(["c", "d", "e"]);
  });

  it("ein einfacher Klick danach fängt neu an", () => {
    klick("a");
    klick("b", { ctrlKey: true });
    klick("e");
    expect(entfTrifft()).toEqual(["e"]);
    expect(siehtGewaehltAus()).toEqual(["e"]);
  });

  it("im Auswahlmodus der schmalen Ansicht kommt die gelesene Mail nicht mit", () => {
    // Dort ist jeder Tipp ein Strg-Klick; offen ist noch die zuletzt gelesene Mail.
    act(() => root.unmount());
    root = createRoot(box);
    act(() =>
      root.render(
        <Probe auswahlmodus anfang={{ gewaehlt: "a", mehrfach: [] }} />,
      ),
    );
    klick("c");
    expect(stand.mehrfach).toEqual(["c"]);
    expect(siehtGewaehltAus()).toEqual(["c"]);
  });
});
