# HaierPi Android preview 0.3.0

Pulpit pokazuje obieg CO i aktualny tryb Quiet, Eco lub Turbo wraz ze stanem FLimit. W zakładce Adaptive aplikacja odczytuje propozycję korekty z serwera, temperaturę w sypialni, moc netto i energię zużytą w okresach obserwacji. Raport porównuje dobowe kWh z Zamela i minuty poniżej 20°C przed i po zmianie przy zbliżonej pogodzie. Dla godzinowych danych HA wyświetla zakres czasu. Pełny raport zawiera starsze zmiany. Zakładka Adaptive pokazuje także bieżącą ocenę wydolności oraz zapisane okna po 30 minut dla każdej z sześciu konfiguracji (łącznie 36), obok liczby pełnych cykli. Propozycję można obejrzeć bez zmiany nastaw pompy.

Aplikacja używa skonfigurowanego adresu panelu i jego sesji. Stan z /v2/api/state jest odczytywany co pięć sekund na pierwszym planie. Raport z /v2/api/adaptive-report pobiera się po wejściu do Adaptive (ponownie po pięciu minutach lub po naciśnięciu przycisku). Starszy serwer może obsługiwać pulpit bez raportu krzywej. Demo używa danych przykładowych. Sterowanie wymaga świeżego odczytu, potwierdzenia oraz akceptacji serwera. Wykresy sesji są przechowywane w pamięci telefonu.

## Budowa i instalacja

Android 8 lub nowszy. Do budowy potrzebne są Java 17, Android SDK Platform 35 i Build Tools 35.0.0. Uruchom `bash android-app/build.sh`. GitHub Actions publikuje podpisany APK i SHA256SUMS.txt. Domyślna budowa preview generuje nowy klucz. Po zainstalowaniu poprzedniego preview Android wymaga jego odinstalowania i ponownego podania adresu panelu. Własny klucz można wskazać przez HAIERPI_KEYSTORE.

Na telefonie wybierz Połączenie i podaj adres swojego HaierPi. Przy wymaganym logowaniu otwórz panel WWW. Dla HTTP korzystaj z zaufanej sieci lokalnej lub VPN. Źródła aplikacji znajdują się na gałęzi feature/android-app. Aktualizację serwera instaluj z właściwej gałęzi Adaptive.
