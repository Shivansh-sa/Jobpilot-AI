import { useEffect } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../auth'

export default function RequireAuth() {
  const { token, openLogin } = useAuth()
  const location = useLocation()
  useEffect(() => {
    if (!token) openLogin()
  }, [openLogin, token])
  if (!token) {
    return <Navigate to="/" replace state={{ from: location.pathname }} />
  }
  return <Outlet />
}
