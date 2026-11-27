import {
  ArrowUpRight,
  BriefcaseBusiness,
  ChartNoAxesCombined,
  CircleUserRound,
  FileUser,
  LogOut,
  Mail,
  Menu,
  Network,
  X,
} from 'lucide-react'
import { useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../auth'

const privateLinks = [
  { to: '/jobs', label: 'Jobs & matching', icon: BriefcaseBusiness },
  { to: '/approvals', label: 'Approval queue', icon: FileUser },
  { to: '/outreach', label: 'HR outreach', icon: Mail },
  { to: '/profile', label: 'Master profile', icon: CircleUserRound },
]

export default function Shell() {
  const { token, setToken, openLogin } = useAuth()
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const location = useLocation()
  const isHome = location.pathname === '/'

  const closeMenu = () => setMobileMenuOpen(false)
  const signOut = () => {
    localStorage.removeItem('jobpilot-token')
    setToken(null)
    closeMenu()
  }

  return (
    <div className="min-h-screen bg-ink text-slate-100">
      <header className="sticky top-0 z-30 border-b border-white/[0.07] bg-ink/90 backdrop-blur-xl">
        <div className="mx-auto flex h-[76px] max-w-[1440px] items-center justify-between px-5 sm:px-8">
          <NavLink to="/" className="flex items-center gap-3" onClick={closeMenu}>
            <span className="brand-mark"><Network size={20} strokeWidth={2.2} /></span>
            <span className="leading-tight">
              <span className="block text-[15px] font-semibold tracking-tight text-white">JobPilot <span className="text-acid">AI</span></span>
              <span className="hidden text-[10px] font-medium uppercase tracking-[0.18em] text-slate-500 sm:block">Autonomous job intelligence</span>
            </span>
          </NavLink>

          <div className="hidden items-center gap-7 md:flex">
            {token && privateLinks.map(({ to, label }) => (
              <NavLink key={to} to={to} className={({ isActive }) => `text-[13px] transition ${isActive ? 'text-white' : 'text-slate-400 hover:text-white'}`}>
                {label}
              </NavLink>
            ))}
            <span className="h-5 w-px bg-white/10" />
            {token ? (
              <button onClick={signOut} className="button-quiet"><LogOut size={15} /> Sign out</button>
            ) : (
              <button onClick={openLogin} className="button-primary !px-4 !py-2.5">Admin login <ArrowUpRight size={15} /></button>
            )}
          </div>
          <button aria-label="Toggle navigation" className="rounded-lg p-2 text-slate-300 md:hidden" onClick={() => setMobileMenuOpen((open) => !open)}>
            {mobileMenuOpen ? <X size={21} /> : <Menu size={21} />}
          </button>
        </div>
        {mobileMenuOpen && (
          <div className="border-t border-white/[0.07] bg-panel px-5 py-4 md:hidden">
            <div className="flex flex-col gap-1">
              <NavLink to="/" onClick={closeMenu} className="mobile-nav-link">Portfolio</NavLink>
              {token && privateLinks.map(({ to, label }) => (
                <NavLink key={to} to={to} onClick={closeMenu} className="mobile-nav-link">{label}</NavLink>
              ))}
              {token ? (
                <button onClick={signOut} className="mobile-nav-link text-left">Sign out</button>
              ) : (
                <button onClick={() => { closeMenu(); openLogin() }} className="mobile-nav-link text-left text-acid">Admin login</button>
              )}
            </div>
          </div>
        )}
      </header>

      {token && !isHome && (
        <aside className="fixed bottom-0 left-0 top-[76px] z-20 hidden w-[226px] border-r border-white/[0.07] bg-[#0b1118] px-4 py-8 lg:block">
          <p className="mb-4 px-3 text-[10px] font-semibold uppercase tracking-[0.2em] text-slate-600">Workspace</p>
          <nav className="space-y-1">
            {privateLinks.map(({ to, label, icon: Icon }) => (
              <NavLink key={to} to={to} className={({ isActive }) => `side-link ${isActive ? 'side-link-active' : ''}`}>
                <Icon size={17} strokeWidth={1.8} /> <span>{label}</span>
              </NavLink>
            ))}
          </nav>
          <div className="absolute bottom-8 left-4 right-4 rounded-xl border border-white/[0.07] bg-white/[0.025] p-4">
            <div className="mb-2 flex items-center gap-2 text-[11px] font-medium text-slate-300"><ChartNoAxesCombined size={14} className="text-acid" /> System status</div>
            <p className="text-[11px] leading-relaxed text-slate-500">Human approval is required before every application.</p>
          </div>
        </aside>
      )}

      <main className={token && !isHome ? 'lg:pl-[226px]' : ''}>
        <Outlet />
      </main>
      <footer className="border-t border-white/[0.06] px-5 py-6 text-center text-[11px] text-slate-600">
        JobPilot AI <span className="mx-2 text-slate-800">/</span> Eligibility-first. Human-approved. Always.
      </footer>
    </div>
  )
}
