import { API_BASE_URL } from "../config";

/**
 * Authenticated fetch wrapper with automatic JWT token refresh.
 *
 * Flow:
 *  1. Makes the request with the current access token.
 *  2. If the server returns 401, tries to exchange the stored refresh
 *     token for a new access/refresh token pair via POST /auth/refresh.
 *  3. On success: persists the new tokens to localStorage, calls
 *     onTokenRefresh(newToken) so React state stays in sync, then
 *     retries the original request with the new token.
 *  4. On failure (no refresh token, or refresh endpoint rejects):
 *     calls onLogout() to clear session and redirects to login.
 *
 * Usage:
 *   const res = await authFetch(url, options, token, handleLogout, setToken);
 *   if (res.status === 401) return; // logout already triggered
 */
export async function authFetch(url, options = {}, token, onLogout, onTokenRefresh) {
  const makeRequest = (accessToken) =>
    fetch(url, {
      ...options,
      headers: {
        ...options.headers,
        Authorization: `Bearer ${accessToken}`,
      },
    });

  let res = await makeRequest(token);

  // Happy path — no refresh needed
  if (res.status !== 401) return res;

  // ── 401 received: attempt silent token refresh ──────────────────────
  const storedRefreshToken = localStorage.getItem("auth-refresh-token");
  if (!storedRefreshToken) {
    onLogout?.();
    return res;
  }

  try {
    const refreshRes = await fetch(`${API_BASE_URL}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: storedRefreshToken }),
    });

    if (!refreshRes.ok) {
      onLogout?.();
      return res;
    }

    const refreshData = await refreshRes.json();
    const newAccessToken = refreshData.access_token;
    const newRefreshToken = refreshData.refresh_token;

    // Persist rotated tokens
    localStorage.setItem("auth-token", newAccessToken);
    localStorage.setItem("auth-refresh-token", newRefreshToken);

    // Notify React so state stays in sync with localStorage
    onTokenRefresh?.(newAccessToken);

    // Retry the original request with the fresh token
    return await makeRequest(newAccessToken);
  } catch {
    onLogout?.();
    return res;
  }
}
