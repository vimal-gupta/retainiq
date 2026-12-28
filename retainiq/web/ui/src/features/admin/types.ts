export interface MasterTreatment { name: string; active: boolean }
export interface Category { key: string; label: string; clinics: number; treatments: MasterTreatment[] }
export interface AdminClinic { slug: string; name: string; category: string; active_treatments: number }
export interface Overview { categories: Category[]; clinics: AdminClinic[] }
export interface AuditEntry { action: string; target: string; actor: string; at: number; detail?: Record<string, unknown> | null }
export interface CountResult { clinics_updated: number; clinics_skipped?: number }
export interface OnboardResult { name: string; owner_email: string; temp_password?: string | null }
export interface SignupRequest { id: string; clinic_name: string; city: string; contact_name: string; email: string; phone: string | null; place_id: string | null; created_at: string; account_exists: boolean }
