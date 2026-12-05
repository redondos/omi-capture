import { api, describe, setSignedOutHandler } from './api';
import type { AuthState } from './types';
import { getPasskey } from './webauthn';

class Session {
  phase = $state<'loading' | 'unreachable' | 'out' | 'in'>('loading');
  auth = $state<AuthState | null>(null);
  problem = $state<string | null>(null);

  async refresh(): Promise<void> {
    try {
      const auth = await api.authState();
      this.auth = auth;
      this.problem = null;
      this.phase = auth.session ? 'in' : 'out';
    } catch (e) {
      this.problem = describe(e);
      if (this.phase === 'loading') this.phase = 'unreachable';
    }
  }

  async passkeySignIn(): Promise<void> {
    const options = await api.loginBegin();
    await api.loginFinish(await getPasskey(options));
  }

  async signOut(): Promise<void> {
    await api.logout();
    await this.refresh();
  }
}

export const session = new Session();

setSignedOutHandler(() => {
  if (session.phase !== 'in') return;
  session.phase = 'out';
  void session.refresh();
});
