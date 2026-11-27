import { useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AuthContext } from './auth'
import LoginModal from './components/LoginModal'
import RequireAuth from './components/RequireAuth'
import Shell from './components/Shell'
import ApprovalsPage from './pages/ApprovalsPage'
import JobsPage from './pages/JobsPage'
import OutreachPage from './pages/OutreachPage'
import PortfolioHome from './pages/PortfolioHome'
import ProfilePage from './pages/ProfilePage'

function readToken() {
  return localStorage.getItem('jobpilot-token')
}

export default function App() {
  const [token, setTokenState] = useState<string | null>(readToken)
  const [loginOpen, setLoginOpen] = useState(false)
  const openLogin = () => setLoginOpen(true)
  const setToken = (nextToken: string | null) => {
    if (nextToken) localStorage.setItem('jobpilot-token', nextToken)
    else localStorage.removeItem('jobpilot-token')
    setTokenState(nextToken)
  }

  return (
    <AuthContext.Provider value={{ token, setToken, openLogin }}>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<PortfolioHome />} />
          <Route element={<RequireAuth />}>
            <Route path="jobs" element={<JobsPage />} />
            <Route path="approvals" element={<ApprovalsPage />} />
            <Route path="outreach" element={<OutreachPage />} />
            <Route path="profile" element={<ProfilePage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
      <LoginModal open={loginOpen} onClose={() => setLoginOpen(false)} onSuccess={setToken} />
    </AuthContext.Provider>
  )
}
