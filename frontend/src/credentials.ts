/** Browser password manager helpers. iOS Home Screen PWAs often cannot use Keychain. */

type PasswordLike = { id: string; password?: string };

function passwordCtor(): (new (opts: { id: string; password: string; name?: string }) => Credential) | null {
  const w = window as unknown as { PasswordCredential?: new (opts: { id: string; password: string; name?: string }) => Credential };
  return w.PasswordCredential || null;
}

export async function storePasswordCredential(email: string, password: string) {
  const id = email.trim();
  if (!id || !password) return;
  try {
    const Ctor = passwordCtor();
    if (!Ctor || !navigator.credentials?.store) return;
    await navigator.credentials.store(new Ctor({ id, password, name: id }));
  } catch {
    /* unsupported or user dismissed */
  }
}

export async function loadPasswordCredential(): Promise<{ email: string; password: string } | null> {
  try {
    if (!navigator.credentials?.get) return null;
    const cred = (await navigator.credentials.get({
      password: true,
      mediation: "optional",
    } as CredentialRequestOptions)) as PasswordLike | null;
    if (!cred?.id || !cred.password) return null;
    return { email: cred.id, password: cred.password };
  } catch {
    return null;
  }
}
