export function signUp(client, email, password) { return client.auth.signUp({ email, password }) }
export function login(client, email, password) { return client.auth.signInWithPassword({ email, password }) }
export function logout(client) { return client.auth.signOut() }
export function restoreSession(client) { return client.auth.getSession() }
