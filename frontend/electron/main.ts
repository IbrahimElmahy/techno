import { app, BrowserWindow, ipcMain, Menu, shell } from 'electron';
import * as path from 'path';
import * as fs from 'fs';

let mainWindow: BrowserWindow | null = null;

function readConfig() {
  // In development, the config is in the project root (frontend/)
  // In packaged app, config.json will be adjacent to the app executable
  let configPath = path.join(app.getAppPath(), 'config.json');

  if (!app.isPackaged) {
    configPath = path.join(__dirname, '../../config.json');
  } else {
    // In production, check if config.json is in the directory of the executable
    const exeDirConfig = path.join(path.dirname(app.getPath('exe')), 'config.json');
    if (fs.existsSync(exeDirConfig)) {
      configPath = exeDirConfig;
    }
  }

  try {
    if (fs.existsSync(configPath)) {
      const data = fs.readFileSync(configPath, 'utf-8');
      return JSON.parse(data);
    }
  } catch (error) {
    console.error('Failed to read config.json:', error);
  }

  // Fallback default
  return { apiUrl: 'http://127.0.0.1:8000' };
}

const LIVE_URL = 'https://app.technothermeg.com/';

const OFFLINE_PAGE = `data:text/html;charset=utf-8,${encodeURIComponent(`<!doctype html><html dir="rtl" lang="ar"><head><meta charset="utf-8"><title>تكنو ثيرم</title>
<style>body{font-family:Tahoma,Arial,sans-serif;background:#f4f7f5;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;color:#1f2d24}
.b{text-align:center}h2{margin:0 0 8px}p{color:#5b6b61;margin:0 0 18px}button{background:#2e7d32;color:#fff;border:0;border-radius:8px;padding:10px 28px;font-size:15px;cursor:pointer}</style></head>
<body><div class="b"><h2>تعذّر الاتصال بالنظام</h2><p>تأكد من اتصال الإنترنت ثم أعد المحاولة.</p><button onclick="location.href='${LIVE_URL}'">إعادة المحاولة</button></div></body></html>`)}`;

function createWindow() {
  const live = app.isPackaged && !process.env.VITE_DEV_SERVER_URL;
  mainWindow = new BrowserWindow({
    width: 1366,
    height: 860,
    show: false,
    title: 'تكنو ثيرم',
    autoHideMenuBar: true,
    webPreferences: live
      ? { contextIsolation: true, nodeIntegration: false }
      : { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, nodeIntegration: false },
  });
  mainWindow.once('ready-to-show', () => { mainWindow?.maximize(); mainWindow?.show(); });

  if (live) {
    Menu.setApplicationMenu(null);
    const appOrigin = new URL(LIVE_URL).origin;
    mainWindow.webContents.setWindowOpenHandler(({ url }) => {
      if (url.startsWith(appOrigin) || url === 'about:blank' || url.startsWith('blob:')) {
        return { action: 'allow', overrideBrowserWindowOptions: { autoHideMenuBar: true } };
      }
      shell.openExternal(url);
      return { action: 'deny' };
    });
    mainWindow.webContents.on('did-fail-load', (_e, code, _d, url, isMain) => {
      if (isMain && code !== -3 && !url.startsWith('data:')) mainWindow?.loadURL(OFFLINE_PAGE);
    });
    mainWindow.loadURL(LIVE_URL);
  } else if (process.env.VITE_DEV_SERVER_URL) {
    mainWindow.loadURL(process.env.VITE_DEV_SERVER_URL);
  } else {
    mainWindow.loadFile(path.join(__dirname, '../dist/index.html'));
  }

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });
}

// Handle IPC config requests from Renderer
ipcMain.handle('get-config', () => {
  return readConfig();
});

// Handle check-for-updates (FR-012)
ipcMain.handle('check-for-updates', async () => {
  const config = readConfig();
  try {
    // Dynamic fetch of desktop app version from backend settings API
    // We mock/stub local fetch using Node http/https/fetch
    const response = await fetch(`${config.apiUrl}/api/v1/settings`);
    if (response.ok) {
      const settings: any = await response.json();
      // Assume backend returns {"desktop_min_version": "1.0.0", "desktop_download_url": "..."}
      const currentVersion = app.getVersion() || '1.0.0';
      const minVersion = settings.desktop_min_version || '1.0.0';
      
      // Basic comparison
      if (currentVersion < minVersion) {
        return {
          updateAvailable: true,
          downloadUrl: settings.desktop_download_url || `${config.apiUrl}/downloads/techno-setup.exe`,
          version: minVersion,
        };
      }
    }
  } catch (err) {
    console.error('Failed to check for updates:', err);
  }
  return { updateAvailable: false };
});

app.whenReady().then(() => {
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
