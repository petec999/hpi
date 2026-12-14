# HaierPi — rejestr wdrożeń i integralności

Ten dokument jest punktem wejścia przed każdą aktualizacją. Aktualny, zweryfikowany odczyt produkcji znajduje się w [deployment-live-baseline.json](deployment-live-baseline.json). Szczegóły badań i chronologiczne notatki: [defrost-investigation-2026-12-14.md](defrost-investigation-2026-12-14.md). Nie zastępować tych plików przypuszczeniami z rozmowy ani stanem brancha Git.

## 2026-12-14 — stan potwierdzony

| Element | SHA-256 / identyfikator | Źródło i status |
|---|---|---|
| /opt/haier/main.py | `6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67` | HA, produkcja, applied |
| _hpi_adaptive_runtime | `d4f69aa7da4c8cc1cee079edc79627f236f288db38f911a9b13d4199dd2b5251` | HA, produkcja |
| Pozostałe moduły | patrz JSON: main.embedded_modules_sha256 | łącznie 15 modułów, odczyt HA |
| /usr/local/sbin/haierpi-maintenance-v2 | `d94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2` | ostatni lokalny pomiar operatora; odtworzony patch Unified Audit |
| /var/lib/haierpi-maintenance-v2/base.py | `854294e6368e24e8aa82c30c9dd91f76d1f3c86034f1d77dd4a790fa70c5f347` | ostatni lokalny pomiar operatora |
| Native Frame Watch v0.2 | plan `f288587b2c301ed41057b67127631683` | applied, install_ok=true, CO przywrócone |
| Commit kandydata | `47f6bcc96fc876abd7406e188a469fe1cfc60192` | manifest i digest w JSON |
| Instalator ręczny | `1386c551591d9d88586f4f4ac68667b1c9d19e52` | SHA-256 `27acfcbe6a6f589a63fc8e7836299189e5a46c691267bf15de1d8cffc05e6ae4`; [CI PASS](https://github.com/petec999/hpi/actions/runs/49267453521) |
| InvocationID | `e4bcaacae28a46ec914e701bb71b256c` | HA, usługa active |

Stan o 11:55:58 CET: Adaptive Auto, ready, brak fault/pending/blocker, CO ON, defrost OFF, świeże R141/R241, obie częstotliwości 40 Hz, kolejka automatyczna OFF. Instalacja potwierdzona; rejestracja ramek jeszcze niezweryfikowana, ponieważ raport o ograniczonej wielkości nie zawiera defrost_trace. Nie interpretować tego jako awarii rejestratora.

## Historia zmian i nieudanych prób

- Oryginalny gateway `da9bb576a229c9ca0b43c71e66af56dc89b777d113ad8afa3e063cae780e6184`, commit `cef63f4d2d4f635c54ea7e608586e95773fbca1b`, nie jest aktualną wersją produkcji. Patch raportu Unified Audit (commit `bc9234adabd8962e3af9574315207c3fa02f3b22`) daje dokładnie aktualny hash d94c50d9… . Zgodność potwierdzono rekonstrukcją i pomiarem lokalnym. Nie przywracać starego gatewaya tylko po to, aby instalator przeszedł preflight.
- Plan cf053fc…: pierwsza próba zatrzymana przez błędny pin gatewaya przed zmianami. Następna próba otrzymała HTTP 403 od sesji odczytowej; CO ON potwierdzono, pliki produkcyjne bez zmian, plan failed. Nie rozszerzać uprawnień sesji.
- Plan 4a179e9…: ręczna przerwa CO nałożyła się na defrost, 240 s było za mało. Timeout bez zmiany main i bez restartu. CO przywrócone. Odczyty historyczne i czasy w notatkach badawczych.
- Plan f288587…: zwiększono limit do 900 s, zachowując istniejący warunek zweryfikowanego CO OFF. Początkowy preflight zablokowany przez Adaptive Manual po utracie rozpoznania zaworu. Operator przywrócił Auto; ponowiona próba zakończona applied. Zmiana main z a7af93fb… na 6e71512f… i nowa invocation potwierdzone odczytem HA. Zmieniono tylko osadzony runtime w main; brak zmian w gatewayu w tym wdrożeniu.

## Obowiązkowy preflight kolejnych wdrożeń

1. Odczytaj najnowszy JSON i aktualną produkcję przez istniejący interfejs maintenance info/plan/report. Zapisz czas, SHA-256 main, wszystkie hashe modułów, invocation i stan usługi. Jeśli zmiana dotyczy gatewaya lub pomocnika, wymagaj świeżego lokalnego odczytu ich sum; nie utożsamiaj poprzedniego pomiaru z dzisiejszym.
2. Ustal dokładny commit źródła, ścieżkę pliku, SHA-256 rzeczywistych bajtów instalatora/manifestu, spodziewany hash starej i nowej wersji. Sprawdź każdy pin z aktualną bazą, rzeczywistymi bajtami repo i aktualnym planem. Nie obliczaj sum z ręcznie przepisanego kodu. Nie pobieraj mutowalnego brancha w poleceniu instalacji.
3. Potwierdź wynik CI dla właściwego commita, w tym testy negatywne. PASS CI nie oznacza wdrożenia. Sprawdź zgodność uprawnień i ścieżki wykonania: sesja raportowa jest odczytowa; dla ręcznej przerwy używaj normalnej autoryzowanej obsługi HA, nie HTTP obejścia.
4. Sprawdź stan Auto/ready, fault, pending, activation_blocker, świeżość telemetrii, CO/CWU, defrost, zawór i priorytety ochronne. Nie inicjuj przerwy CO w aktywnym defroście. Zachowaj istniejące potwierdzenia postoju oraz blokady. Nie odcinaj zasilania ani nie wymuszaj fizycznego zatrzymania. Jeżeli nie ma właściwych warunków, nie zaczynaj wdrożenia.
5. Przygotuj kandydat bez zapisu produkcji, sprawdź dokładny plan/digest, uzyskaj wymaganą zgodę na konkretną zmianę. Jedna kolejka/instalacja naraz. Nie ponawiaj terminalnie nieudanego planu i nie stosuj starej zgody do nowego digestu. Przy braku uprawnień zgłoś blokadę.
6. Po instalacji sprawdź stan applied, install_ok, oczekiwane hashe main/modułów, zmianę invocation (jeśli plan przewidywał restart), active, świeżą telemetrię, przywrócenie CO i właściwy tryb Adaptive. Zweryfikuj konkretną funkcję niezależnie od instalacji. Brak danych oznacza „niezweryfikowane”, nie „PASS”.
7. Zaktualizuj JSON dopiero na podstawie potwierdzonego odczytu produkcji i dopisz chronologiczny wpis do tego rejestru. Nie nadpisuj poprawnej bazy wersją tylko przygotowaną. Przechowuj nieudane próby i przyczynę, stare/nowe sumy, commit, testy, zakres, rollback i niezweryfikowane elementy. Przy zmianie rozbieżnej z planem przerwij kolejne wdrożenia i zdiagnozuj.

## Statusy

- **prepared/staged** — kandydat, nie produkcja.
- **CI passed** — testy konkretnego commita, nie produkcja.
- **applied / deployment verified** — zgodny odczyt żywego systemu, wymagane potwierdzenia.
- **function verified** — niezależne potwierdzenie działania wdrożonej funkcji.
- **failed / partial / unverified** — zachowaj dowody i nie uruchamiaj ponownie w ciemno.

Rejestr nie zawiera poświadczeń. Zmiany dokumentacji nie wymagają restartu ani zmian ustawień pompy.

## 2026-12-14 — potwierdzenie działania rejestratora

Native Frame Watch v0.2: **function verified**. Sesja c9f251d96b1f41dfb840a749fd0c207d, surowe ramki D6 pozyskane przez lokalny analizator odczytowy. Zgłoszona przez analizator suma SHA-256 pełnych linii prefiksu rosnącego pliku: b57ae8c43c530dd393262852f0846bbe77e1c73f8363eec0fd60c9da27358b50 (9 149 951 bajtów; nie suma całego późniejszego pliku, nie przeliczona niezależnie w HA). 6314 unikalnych zapisanych próbek, 1718 w oknie D6. Źródło i wyniki: [native-d6-evidence-2026-12-14.json](native-d6-evidence-2026-12-14.json), [notatki badawcze](defrost-investigation-2026-12-14.md). Aktualizacja wcześniejszego statusu „rejestracja niezweryfikowana” w tym rejestrze i bazie JSON. Ponowny odczyt produkcji potwierdził niezmienione sumy wszystkich 15 modułów i main, tę samą invocation, applied, service active, Auto/ready i brak fault. Bez zmian produkcji, restartu i zmiany dekodera. Bieżące działanie rejestratora odróżniać od historycznie potwierdzonego zapisu.
