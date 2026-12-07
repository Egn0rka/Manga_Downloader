# Manga_DownLoder
A Python desktop application for quickly scanning and multithreaded downloading of manga, manhwa, and webtoons.(created primarily with the help of AI)
## Supported Websites

* **Homeland Lib.Social:** MangaLib, HentaiLib, SlashLib, YaoiLib
* **Other platforms:** Manga18FX, Webtoon.xyz, Senkuro.com|Senkognito.com

## Features

* **Support for translation branches (`.lib`):** automatic detection of all translator teams, filtering the list of chapters by translator, and automatic sorting of saved folders by team name.
*  For `.lib` — fetching pages via an internal JS API or fast atomic scrolling with parallel loading across 5 threads.
*  For `Manga18FX` and `Webtoon.xyz` — automatic expansion of the chapter list (`Show More`), instant page retrieval from the DOM without scrolling, and loading across 10 threads.
* **Convenient chapter selection:** load the entire title, select a range (e.g., `10-25` or `106`), or load a specific chapter directly via a link.
* **Multilingual interface:** Ukrainian, English, Russian (stored in `settings.json`).

## How to use 

### For `.lib` sites (MangaLib, HentaiLib, SlashLib) | `Senkoro` | `Mangadex`
1. Open the desired title and go to the **Chapters** tab.
2. Copy the URL and paste it into the **URL** field in the program, then click **Get Chapters**.
3. Select the translation team (branch) and the desired chapters (or enter a range like `10-20`), then click **Download Selected Chapters**.

### For `webtoon.xyz`,`manga18fx.com`.
1. Open the desired title page.
2. Copy the URL and paste it into the **URL** field in the program, then click **Get Chapters**.
3. Select the chapters you want (or enter a range), then click **Download Selected Chapters**.


![Main window](screenshots/main_window.png)
*Main application window*

![Search for chapters](screenshots/search_for_chapters.png)
*Chapter scanning and translator branch selection*

![Download confirmation](screenshots/download_confirmation.png)
*Download Progress & Confirmation*

![Uploaded to folders](screenshots/uploaded_to_folders.png)
*Organized Output Folders*

## Project Structure

* `app_pyside.py` - Graphical user interface (PySide6) and background threads.
* `core.py` - Multithreaded Loading Orchestrator and GUI Facade.
* `i18n.py` - Тranslation dictionaries and language settings storage.
* `browser.py` - Chromium Settings (CDP), Bypassing Cloudflare, 18+, and AdBlock.
* `utils.py` - Normalizing headings, filtering ranges, sanitizing paths.
* `requirements.txt` - А list of libraries required to run the project from source code.
* `sites/` - Isolated website providers.
* `__init__.py` - URL Registration and Routing.
* `base.py` - BaseSiteProvider Base Contract.
* `mangadex.py` - MangaDex (official REST API, originals /data/).
* `lib_social.py` - MangaLib, HentaiLib, SlashLib, YaoiLib (auto-portrait mode added).
* `madara.py` - Manga18FX, Webtoon.xyz (instant DOM parsing).
* `senkuro.py` - Senkuro / Senkognito (auto-portrait mode added).

## Running the Pre-built Build 

1. Go to the **Releases** section of this repository and download the `.exe` file (or linux file with the inscription "for.arch")
2. Make sure you have **Google Chrome** or **Microsoft Edge** installed on your PC (required for `DrissionPage` to work).
3. Run the `.exe` file. A `Downloads` folder and a `settings.json` configuration file will be created automatically next to the executable file.

## Running from Source Code and Building

### Prerequisites
* **Python 3.10+**
* **Google Chrome** or **Chromium** installed on your system (required for browser automation via DrissionPage).

### Installing Dependencies
Clone the repository, create a virtual environment, and install the required packages:

**Linux / macOS:**
```bash
git clone [https://github.com/Egn0rka/Manga_Downloader.git](https://github.com/Egn0rka/Manga_Downloader.git)
cd Manga_Downloader
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell / CMD):**
```powershell
git clone [https://github.com/Egn0rka/Manga_Downloader.git](https://github.com/Egn0rka/Manga_Downloader.git)
cd Manga_Downloader
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### Running from Source
With the virtual environment activated, launch the application:
```bash
python app_pyside.py
```

### Building Standalone Executable
To package the application into a single executable file using **PyInstaller**:

```bash
pip install pyinstaller
python -m PyInstaller --noconsole --onefile --collect-data DrissionPage --name "MangaDownloader" app_pyside.py
```

The compiled executable will be generated inside the `dist/` folder (`dist/MangaLoader` on Linux or `dist/MangaLoader.exe` on Windows).
