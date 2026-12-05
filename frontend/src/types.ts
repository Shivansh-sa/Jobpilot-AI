export interface PublicStats {
  total_jobs_discovered: number
  jobs_analyzed: number
  eligible_jobs: number
  ineligible_jobs: number
  average_match_score: number | null
  status_funnel: Record<string, number>
  source_breakdown: Record<string, number>
}

export interface Job {
  id: string
  fingerprint: string
  source: string
  external_id: string | null
  company_name: string
  job_title: string
  job_url: string
  apply_url: string | null
  location_raw: string | null
  is_remote: boolean
  salary_min: number | null
  salary_max: number | null
  salary_currency: string | null
  experience_min_years: number | null
  description_clean: string | null
  applicant_count: number | null
  applicant_count_is_estimate: boolean
  posted_at: string | null
  discovered_at: string
  match_score: number | null
  match_tier: 'Strong' | 'Moderate' | 'Weak' | 'Ineligible' | null
  is_eligible: boolean | null
  is_entry_level: boolean
  is_fresher: boolean
  region: 'Lucknow' | 'India Remote' | 'Worldwide Remote' | 'Other'
  role_category: 'Software Developer' | 'Python / Backend' | 'Full Stack' | 'AI / ML' | 'Other'
  ineligibility_reasons: string[]
  matched_skills: string[]
  missing_skills: string[]
  score_explanation: string | null
}

export interface Application {
  id: string
  job_id: string
  job_title: string
  company_name: string
  match_score: number
  status: string
  resume_version_path: string | null
  cover_letter_text: string | null
  application_method: string | null
  apply_url: string | null
  channel: string | null
  confirmation_reference: string | null
  applied_at: string | null
  follow_up_date: string | null
  notes: string | null
}

export interface DailyLogItem {
  id: string
  job_title: string
  company: string
  match_score: number
  channel: string
  status: string
  hr_email: string | null
  apply_url: string | null
  applied_at: string
}

export interface DailyLogGroup {
  date: string
  count: number
  items: DailyLogItem[]
}

export interface DailyLogResponse {
  timezone: string
  today: string
  total: number
  groups: DailyLogGroup[]
}

export interface BrowserApplyResponse {
  application: Application
  status: 'submitted' | 'needs_human_input' | 'error'
  channel: string | null
  reason: string | null
  screenshot_path: string | null
}

export interface BrowserApplyBatchResponse {
  total: number
  items: BrowserApplyResponse[]
}

export interface ColdMailBatchResponse {
  total: number
  sent: number
  skipped: number
  items: Array<{
    application: Application
    status: string
    hr_email: string | null
    reason: string | null
  }>
}

export interface Profile {
  basics: {
    name: string
    location: string | null
    email: string | null
    phone: string | null
    headline: string | null
    links: string[]
  }
  target_roles: string[]
  preferences: {
    work_mode: string
    employment_type: string
    relocation: boolean
    target_salary: string
    salary_min: number | null
    salary_max: number | null
    currency: string
  }
  skills: string[]
  experience: Array<{
    role: string
    company: string
    description: string[]
    start_date: string | null
    end_date: string | null
  }>
  projects: Array<{
    name: string
    description: string
    technologies: string[]
  }>
  education: Array<{
    institution: string
    degree: string
    field_of_study: string | null
    year: string | null
    location: string | null
  }>
  certifications: Array<{
    name: string
    issuer: string | null
    year: string | null
  }>
}

export interface OutreachDraft {
  id: string
  application_id: string
  hr_name: string | null
  hr_role: string | null
  hr_email: string | null
  source_verification: string | null
  gmail_draft_id: string | null
  gmail_message_id: string | null
  subject: string | null
  body_text: string | null
  email_status: string
  sent_at: string | null
}
