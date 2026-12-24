"use client";

import { createContext, type ReactNode, useCallback, useContext, useEffect, useState } from "react";

import {
  apiFetch,
  type AuthSessionResponse,
  type AuthUserSummary,
  type OrganizationMembershipSummary,
} from "@/lib/api-client";

const STORAGE_KEY = "finpilot.auth.session.v1";

interface StoredSession {
  accessToken: string;
  refreshToken: string | null;
  user: AuthUserSummary;
  organizations: OrganizationMembershipSummary[];
  activeOrganizationId: string | null;
}

interface AuthContextValue {
  isReady: boolean;
  accessToken: string | null;
  refreshToken: string | null;
  user: AuthUserSummary | null;
  organizations: OrganizationMembershipSummary[];
  activeOrganizationId: string | null;
  activeOrganization: OrganizationMembershipSummary | null;
  applyAuthSession: (session: AuthSessionResponse) => void;
  setActiveOrganizationId: (orgId: string) => void;
  refreshMe: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<StoredSession | null>(null);
  const [isReady, setIsReady] = useState(false);

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        setState(JSON.parse(raw) as StoredSession);
      }
    } catch {
      window.localStorage.removeItem(STORAGE_KEY);
    } finally {
      setIsReady(true);
    }
  }, []);

  const persist = useCallback((next: StoredSession | null) => {
    setState(next);
    if (next) {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } else {
      window.localStorage.removeItem(STORAGE_KEY);
    }
  }, []);

  const applyAuthSession = useCallback(
    (session: AuthSessionResponse) => {
      const prevOrgId = state?.activeOrganizationId;
      const validPrev = session.organizations.some((org) => org.organization_id === prevOrgId);
      const activeOrganizationId = validPrev
        ? (prevOrgId ?? null)
        : (session.organizations[0]?.organization_id ?? null);

      persist({
        accessToken: session.access_token,
        refreshToken: session.refresh_token,
        user: session.user,
        organizations: session.organizations,
        activeOrganizationId,
      });
    },
    [persist, state?.activeOrganizationId],
  );

  const setActiveOrganizationId = useCallback(
    (orgId: string) => {
      if (!state) return;
      persist({ ...state, activeOrganizationId: orgId });
    },
    [persist, state],
  );

  const refreshMe = useCallback(async () => {
    if (!state?.accessToken) return;
    const me = await apiFetch<{
      user: AuthUserSummary;
      organizations: OrganizationMembershipSummary[];
    }>("/api/v1/auth/me", { token: state.accessToken });

    const validActive = me.organizations.some(
      (org) => org.organization_id === state.activeOrganizationId,
    );
    persist({
      ...state,
      user: me.user,
      organizations: me.organizations,
      activeOrganizationId: validActive
        ? state.activeOrganizationId
        : (me.organizations[0]?.organization_id ?? null),
    });
  }, [persist, state]);

  const signOut = useCallback(async () => {
    if (state?.accessToken) {
      try {
        await apiFetch("/api/v1/auth/logout", {
          method: "POST",
          token: state.accessToken,
        });
      } catch {
        // Clear local session regardless of remote token expiry.
      }
    }
    persist(null);
  }, [persist, state?.accessToken]);

  const activeOrganization =
    state?.organizations.find((org) => org.organization_id === state.activeOrganizationId) ?? null;

  return (
    <AuthContext.Provider
      value={{
        isReady,
        accessToken: state?.accessToken ?? null,
        refreshToken: state?.refreshToken ?? null,
        user: state?.user ?? null,
        organizations: state?.organizations ?? [],
        activeOrganizationId: state?.activeOrganizationId ?? null,
        activeOrganization,
        applyAuthSession,
        setActiveOrganizationId,
        refreshMe,
        signOut,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return ctx;
}
