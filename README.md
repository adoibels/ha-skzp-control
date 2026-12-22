<div align="center">

<a href="https://github.com/adoibels/ha-skzp-control"><img src="https://raw.githubusercontent.com/adoibels/ha-skzp-control/main/custom_components/skzp_control/brand/icon.png" alt="Logo SKZP Control" width="96"></a>

# SKZP Control

[![Wydanie](https://img.shields.io/github/v/release/adoibels/ha-skzp-control?label=Wydanie)](https://github.com/adoibels/ha-skzp-control/releases/latest)
[![Pobrania](https://img.shields.io/github/downloads/adoibels/ha-skzp-control/total?label=Pobrania)](https://github.com/adoibels/ha-skzp-control/releases)
[![Licencja MIT](https://img.shields.io/github/license/adoibels/ha-skzp-control?label=Licencja)](https://github.com/adoibels/ha-skzp-control/blob/main/LICENSE)

Integracja Home Assistant do odczytu danych i zmiany ustawień sterowników kotłów SKZP firmy Timel. Działa w sieci lokalnej, bez pośrednictwa serwera producenta.

</div>

## Obsługiwane sterowniki

- SKZP-02
- SKZP-04
- SKZP-05

Integracja rozpoznaje model automatycznie. Dostępne encje i funkcje zależą od modelu i wersji oprogramowania sterownika.

## Funkcje

- **Odczyt danych** – temperatury, stany pracy, moc kotła i alarmy.
- **Paliwo** – zużycie, ilość w zasobniku i przewidywany czas do wyczerpania.
- **Sterowanie** – rozpalanie, wygaszanie, kasowanie alarmów oraz włączanie i wyłączanie sterownika.
- **Nastawy** – temperatury i tryby pracy kotła, obiegów CO, CWU, cyrkulacji i bufora oraz parametry palnika.
- **Programy czasowe** – edycja programów kotła, obiegów CO, CWU i cyrkulacji.
- **Profile nastaw** – zapis nastaw i programów czasowych, wczytywanie ich do sterownika oraz import i eksport plików.
- **Powiadomienia** – informacja o utracie i przywróceniu połączenia ze sterownikiem.
- **Kontrolka na panelu** – opcjonalna zielona kropka na panelu sterownika, która pokazuje połączenie z Home Assistant.

## Instalacja

Wymagany jest Home Assistant 2025.11 lub nowszy.

### Przez Marketplace

[![Otwórz w Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=adoibels&repository=ha-skzp-control&category=integration)

Kliknij przycisk i zainstaluj integrację. Możesz też dodać repozytorium samodzielnie:

1. Otwórz **Ustawienia → Marketplace** i wybierz **Dodaj z linku**.
2. Wpisz adres `https://github.com/adoibels/ha-skzp-control` i wybierz **Utwórz**.
3. Wyszukaj **SKZP Control**, otwórz je i wybierz **Zainstaluj**.
4. Jeśli Home Assistant poprosi o ponowne uruchomienie, uruchom go ponownie.

W Home Assistant starszym niż 2026.11 użyj HACS: z menu **⋮** wybierz **Niestandardowe repozytoria**, dodaj ten sam adres z typem **Integracja**, pobierz **SKZP Control** i uruchom ponownie Home Assistant.

### Ręcznie

1. Pobierz `skzp_control.zip` z [najnowszego wydania](https://github.com/adoibels/ha-skzp-control/releases/latest).
2. Utwórz katalog `/config/custom_components/skzp_control/` i rozpakuj do niego zawartość pliku.
3. Uruchom ponownie Home Assistant.

## Konfiguracja modułu

Integracja działa z modułami, które udostępniają dane sterownika w trybie serwera TCP. Poniższa instrukcja dotyczy modułów ETH-01C i ETH-02C firmy Timel. Inny moduł ustaw w trybie serwera TCP zgodnie z jego instrukcją.

### ETH-01C i ETH-02C

Sterownik ustawia moduł w trybie klienta, który łączy się z serwerem wpisanym w sterowniku. Tryb serwera TCP ustawisz w programie WIZnet S2E Configuration Tool.

> [!WARNING]
> Po tej zmianie aplikacja producenta nie będzie działać. Możesz do niej wrócić w każdej chwili, zobacz [Zmiana ustawień w sterowniku](#zmiana-ustawień-w-sterowniku).

1. Podłącz moduł do sterownika i sieci lokalnej.
2. Na komputerze z systemem Windows w tej samej sieci pobierz i uruchom [WIZnet S2E Configuration Tool](https://github.com/Wiznet/WIZnet-S2E-Tool-GUI/releases/latest) (plik `.exe` z sekcji **Assets**).
3. Kliknij **Device Search** i wybierz moduł. Jeśli nie widać ETH-01C, zaznacz **WIZ1x0SR (UDP:1460)** i wyszukaj ponownie.
4. Wybierz **Static** i wpisz:
   - **Local IP** – wolny adres spoza zakresu DHCP routera lub zarezerwowany w nim dla modułu, np. `192.168.1.50`,
   - **Subnet mask** – zwykle `255.255.255.0`,
   - **Gateway** – adres routera, np. `192.168.1.1`.
5. Ustaw tryb serwera TCP i port, np. `5000`:
   - **ETH-02C** – w **Operation mode** wybierz **TCP server**, a port wpisz w polu **Local port**. Nie używaj portów `50001`–`50003`.
   - **ETH-01C** – w zakładce **Mode & Serial** wybierz **Server**, a port wpisz w zakładce **Network** w polu **Port** obok **Local IP**. Nie używaj portów `1460`, `1461` i `1470`.
6. Kliknij **Apply Settings**, a potem ponownie **Device Search** i sprawdź, czy zmiany się zapisały.

#### Zmiana ustawień w sterowniku

Zatwierdzenie ustawień serwera lub sieci w sterowniku nadpisuje adres modułu i przywraca tryb klienta. Integracja przestaje wtedy działać i trzeba ponownie skonfigurować moduł.

Aby wrócić do aplikacji producenta, otwórz w sterowniku **OPCJE → INTERNET → SERWER**, sprawdź identyfikator, PIN, adres i port serwera, a potem je zatwierdź.

## Dodanie integracji

1. Otwórz **Ustawienia → Urządzenia oraz usługi → Dodaj integrację** i wyszukaj **SKZP Control**.
2. Wpisz **Adres IP** i **Port TCP** ustawione w module.
3. Po wykryciu sterownika wybierz sposób konfiguracji:
   - **Szybka** – zalecany wybór encji i domyślne ustawienia,
   - **Zaawansowana** – własny wybór encji i ustawień.

W opcjach integracji zmienisz wybór encji i ustawienia zaawansowane, edytujesz programy czasowe i zarządzasz profilami nastaw.

## Zgłaszanie problemów

Opisz problem w [Issues](https://github.com/adoibels/ha-skzp-control/issues) i podaj:

- model sterownika i wersję jego oprogramowania,
- model modułu, a przy problemach z połączeniem także zrzut jego ustawień,
- wersję Home Assistant i integracji,
- plik diagnostyczny z menu **⋮** integracji lub fragment logów.

Identyfikator, PIN i token są w pliku diagnostycznym ukryte. Z logów i zrzutów ekranu usuń dane poufne przed publikacją.

Pytania i opinie możesz też zostawić w [wątku na forum info-ogrzewanie.pl](https://forum.info-ogrzewanie.pl/topic/54307-skzp-control-integracja-sterownik%C3%B3w-skzp-z-home-assistant/).

## Zastrzeżenia

Integracja nie jest wspierana ani zatwierdzona przez firmę TIMEL Tomasz Brzozowski.

## Prawa autorskie i licencja

Copyright (c) 2026 adoibels. Udostępniono na licencji [MIT](https://github.com/adoibels/ha-skzp-control/blob/main/LICENSE).

Ikona pochodzi z [Phosphor Icons](https://phosphoricons.com) i jest udostępniona na licencji [MIT](https://github.com/adoibels/ha-skzp-control/blob/main/custom_components/skzp_control/brand/LICENSE).
