import { createContext, useContext } from 'react'

interface AuthContextValue {
  token: string | null
  setToken: (token: string | null) => void
  openLogin: () => void
}

export const AuthContext = createContext<AuthContextValue>({
  token: null,
  setToken: () => undefined,
  openLogin: () => undefined,
})

export function useAuth() {
  return useContext(AuthContext)
}
