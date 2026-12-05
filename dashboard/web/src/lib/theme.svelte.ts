export type ThemePref = 'system' | 'light' | 'dark';

const KEY = 'omi-theme';
const BAR = { light: '#1d2430', dark: '#0e0f12' };

function stored(): ThemePref {
  try {
    const v = localStorage.getItem(KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

function persist(pref: ThemePref): boolean {
  try {
    if (pref === 'system') localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, pref);
    return true;
  } catch {
    return false;
  }
}

class Theme {
  pref = $state<ThemePref>(stored());
  remembered = $state(true);
  #system = window.matchMedia('(prefers-color-scheme: dark)');

  constructor() {
    this.#system.addEventListener('change', () => this.#apply());
  }

  set(pref: ThemePref): void {
    this.pref = pref;
    this.remembered = persist(pref);
    this.#apply();
  }

  #apply(): void {
    const dark = this.pref === 'dark' || (this.pref === 'system' && this.#system.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute('content', dark ? BAR.dark : BAR.light);
  }
}

export const theme = new Theme();
