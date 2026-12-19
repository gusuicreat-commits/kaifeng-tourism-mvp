export type ItemType = 'place' | 'program' | 'food' | 'vendor'
export type Priority = 'must' | 'want' | 'backup'
export type Group = 'play' | 'eat'
export type Json = Record<string, any>
export interface Media {
  path: string
  kind: string
  usage_scope?: string | null
  caption?: string | null
}
export interface CatalogLocation {
  longitude: number | null
  latitude: number | null
  coordinate_system: string
  address: string | null
}
export interface CatalogPlaceRef extends CatalogLocation {
  place_id: string
  name: string
  has_coordinates: boolean
}
export interface CatalogItem {
  item_id: string
  item_type: ItemType
  title: string
  category: string | null
  summary: string | null
  cover: Media | null
  vendor_count?: number | null
  program_count?: number | null
  status: Json
  place: CatalogPlaceRef | null
}
export interface ProgramTicketInclusion {
  inclusion_id: string
  inclusion_status: 'included_in_park_ticket' | 'separate_ticket'
  ticket_product_id: string | null
  ticket_product_name: string | null
  evidence_note: string | null
  status: Json
  sources: { source_id: string; name: string; source_type: string; url: string | null }[]
}
export type CatalogDetail = Json & { item_id: string; title: string } & (
  | (CatalogLocation & { item_type: 'place' })
  | { item_type: 'vendor'; place: CatalogPlaceRef | null }
  | { item_type: 'program'; place: CatalogPlaceRef | null; ticket_inclusions?: ProgramTicketInclusion[] }
  | { item_type: 'food' }
)
export interface ParkSession {
  session_id: string
  business_date: string
  starts_at: string
  ends_at: string | null
  stage_name: string | null
  estimated_minutes: number | null
  schedule_basis?: 'dated' | 'regular'
  schedule_note?: string | null
}
export interface ParkProgram {
  item_id: string
  program_id: string
  name: string
  stage_name: string | null
  sessions: ParkSession[]
}
export interface BasketItem {
  item_id: string
  item_type: ItemType
  title: string
  priority: Priority
  rank: number | null
  note: string | null
  expression?: Json
}
// 素材篮里的一项：updated_revision 是这一项最后一次改动时的素材篮版本（自动保存据此认出别处有没有改过）。
// note_timing 是备注里认出的时段与日期及其原话，游客点“按这个排”后才写进偏好。
export interface BasketEntry extends BasketItem {
  updated_revision: number
  note_timing?: {
    timing: { date?: string; trip_day?: number; date_label?: string; start?: string; end?: string; time_label?: string }
    quote: string
  }
}
export interface Snapshot {
  snapshot_id: string
  created_at: string
  entries: (BasketItem & { interest_group: Group })[]
}
export interface Trip {
  trip_id: string
  lifecycle: string
  basket_revision: number
  progress_version: number
  lodging_revision: number
  expense_revision: number
  overnights: Overnight[]
  current_itinerary_version_id: string | null
  needs_interest_confirmation: boolean
  current_interest_snapshot: { snapshot_id: string; created_at: string } | null
  basket: Record<Group, Record<Priority, BasketEntry[]>>
  latest_job: { job_id: string; status: string; is_current_input: boolean } | null
  latest_adjustment?: NonNullable<Trip['latest_job']> | null
  facts_resume?: { state: 'none' | 'partial' | 'ready'; resolved: number; open_blocking: number; job_id: string | null }
}
export type FieldState = 'unset' | 'unlimited' | 'value'
export interface FieldValue {
  state: FieldState
  value: any
  strength: 'hard' | 'soft' | null
  updated_revision?: number
}
export interface Requirements {
  revision: number
  fields: Record<string, FieldValue>
  missing_key_requirements: string[]
  needs_recheck: { field: string; reason: string }[]
  open_questions?: Question[]
  adjustment?: { text?: string; job_id?: string } | null
  pending_free_periods?: { date: string; label: string; window: { start: string; end: string } }[]
  free_period_notices?: string[]
  adjusted_fields?: string[]
}
export interface PageContext {
  route: string
  item_id?: string
  date?: string
}
export type OutcomeKind =
  | 'saved'
  | 'replanning'
  | 'proposal'
  | 'question'
  | 'next_step'
  | 'not_applied'
  | 'confirmation_required'
  | 'traveler_note_added'
  | 'traveler_note_removed'
  | 'traveler_note_not_applied'
  | 'arrange_card'
export interface OutcomeLine {
  kind: OutcomeKind
  text: string
  note_id?: string
  note_text?: string
  reason?: string
  action?: 'confirm_interests' | 'generate_plan' | 'view_basket' | null
  job_id?: string | null
}
export interface QuestionAnswer extends Requirements {
  applied: Json[]
  rejected: Json[]
  next_question?: Question | null
  next_step?: OutcomeLine | null
  follow_up_message_id?: string | null
}
export interface Question {
  question_id: string
  fields: string[]
  card: Json
  status: 'open' | 'answered' | 'superseded' | 'cancelled'
}
export interface Proposal {
  proposal_id: string
  trip_id: string
  kind?: string
  status: string
  payload: Json
  premise_status: string
  /** Trip versions the proposal was made against; once the trip moves on, accepting it is refused (409 proposal_stale). */
  expected_versions?: { basket_revision: number; interest_snapshot_id: string | null; requirement_revision: number } | null
}
export interface AssistantResponse {
  conversation_id: string
  message_id: string
  display_text: string
  visible_answer: string | null
  outcome_lines: OutcomeLine[]
  proposals: Proposal[]
  questions: Question[]
  confirmation_buttons: { kind: string; candidate_id?: string }[]
  job: Job | null
  candidate: Candidate | null
  applied?: Json[]
  resume: { pending_question_ids: string[]; latest_job_status: string | null }
  stop_reason: string
}
export interface AssistantInput {
  text: string
  channel: 'text' | 'voice'
  page_context: PageContext
}
export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  visible_answer?: string | null
  outcome_lines?: OutcomeLine[]
  retry?: AssistantInput
  unavailable?: boolean
}
export interface Gap extends Json {
  field: string
  object_id?: string
  date?: string
  reason?: string
}
export interface OpeningIssue {
  item_id: string
  title: string
  item_type: string
  days: {
    date: string
    reason: 'closed' | 'outside_hours' | 'session_cancelled' | 'unknown'
    travel_window: { start: string; end: string }
    places?: { name?: string; reason: string; hours?: { start: number; end: number; last_entry?: number | null }[] }[]
  }[]
}
export type JobProgress =
  | { stage: 'routes'; day_index: number; day_count: number; done: number; total: number; started_at: string; for_lodging?: boolean }
  // 挑住宿时的 solve 不带开始时刻，正式排行程的 solve 带。
  | { stage: 'solve'; started_at?: string; max_seconds?: number }
export interface Job {
  job_id: string
  trip_id: string
  kind?: string
  status: string
  business_result: string | null
  is_current_input: boolean
  can_preview_adjustment?: boolean
  cancel_requested: boolean
  progress?: JobProgress | null
  result_ref: {
    candidate_id?: string
    conflict_report_id?: string
    needs?: Gap[]
    gaps?: Gap[]
    opening_issues?: OpeningIssue[]
    coverage_exception_offers?: Json[]
    visit_duration_estimates?: (VisitDuration & { item_id: string; title: string; kind?: string; date?: string; suggest_park_projects?: boolean })[]
  } | null
  error: { code: string; detail?: string } | null
  events: Json[]
  input: Json
}
export interface VisitDuration {
  minutes: number
  min: number
  max: number
  basis: 'user' | 'data' | 'model_estimate' | 'meal_default' | 'type_default' | 'session' | 'program_evidence' | 'similar_programs' | 'park_projects'
  explanation: string
  capped?: boolean
}
export interface Activity extends Json {
  activity_id: string
  title: string
  kind: string
  start: number
  end: number
  origin: string
  parent_activity_id: string | null
  selected_vendor: Json | null
  meal_pick?: { list: string; rank: number; dish: string } | null
  meal_note?: string | null
  schedule_basis?: 'dated' | 'regular'
  schedule_note?: string | null
  item_id?: string | null
  satisfies_items?: string[]
  place?: Endpoint | null
  visit_duration?: VisitDuration | null
  suggest_park_projects?: boolean
  progress?: { state: string; at: string | null; last_event_id: string | null }
}
export interface Transfer {
  from_activity_id?: string | null
  to_activity_id?: string | null
  estimate?: {
    mode?: string | null
    minutes?: number | null
    peak_added_min?: number | null
    from_loc?: string | null
    to_loc?: string | null
    source_ref?: {
      note?: string | null
      modes?: Record<string, { distance_m?: number | null }> | null
      departure_basis?: string | null
    } | null
  } | null
}
export interface Endpoint {
  label: string
  place_id?: string | null
  address?: string | null
  poi_id?: string | null
  source?: 'catalog' | 'amap_poi' | 'map_pick' | null
  lon?: number | null
  lat?: number | null
  coordinate_system: 'gcj02' | 'wgs84' | 'unknown'
}
export type LodgingKind = 'hotel_candidate' | 'user_booked' | 'custom_location'
export interface LodgingQuote {
  known: boolean
  amount_minor: number | null
  unit: 'room_night'
  price_basis?: 'display_reference'
}
export interface Overnight {
  night_date: string
  kind: LodgingKind
  place: Endpoint
  quote: LodgingQuote
  booked: boolean
  provider_snapshot_id?: string | null
}
export interface HotelOption {
  hotel_id: string
  name: string
  address: string | null
  price_display: string | null
  price_minor: number | null
  price_basis?: string
  booking_url?: string | null
  location: Omit<Endpoint, 'label'> | null
}
export interface HotelOptions {
  status: string
  reason?: string | null
  error?: { code: string } | null
  snapshot_id: string
  fetched_at?: string
  price_basis?: string
  data: { hotels: HotelOption[]; price_basis?: string } | null
}
export interface PlannedStay extends Overnight {
  hotel_id?: string
  quoted_at?: string | null
  booking_url?: string | null
  selection?: 'system_recommended' | 'selected'
  booking: 'not_booked' | 'user_booked'
  alternatives?: PlannedStay[]
}
export interface PlanDay {
  diet_notes?: string[]
  date: string
  activities: Activity[]
  transfers?: Transfer[] | null
  start?: Endpoint | null
  end?: Endpoint | null
  overnight?: PlannedStay
  free_time_suggestions?: FreeTimePeriod[]
}
export interface FreeTimeItem {
  item_id: string
  item_type: 'place' | 'food' | 'vendor'
  title: string
  category_label: string
  venue: string | null
  distance_m: number
  anchor: string
  opening: { start: number; end: number; last_entry: number | null; note: string }
  visit_duration: { minutes: number; explanation: string }
  supply_note: string | null
  reason: string
}
export interface FreeTimePeriod {
  date: string
  start: number
  end: number
  minutes: number
  items: FreeTimeItem[]
}
export interface Weather {
  date: string
  status: string
  reason?: string | null
  error?: { code: string } | null
  data?: {
    temp_min?: string | number | null
    temp_max?: string | number | null
    text_day?: string | null
    text_night?: string | null
  } | null
}
export interface CostItem extends Json {
  date: string
  category: string
  known: boolean
  amount_minor: number | null
  unit: string
  quantity: number
  reason?: string | null
  ticket_first_date?: string | null
}
export interface Costs {
  expense_offset_note?: string
  items: CostItem[]
  known_total_minor: number
  known_count?: number
  full_price_estimate_count?: number
  unknown_count: number
  by_category: Record<string, { known_total_minor: number; unknown_count: number; known_count?: number }>
}
export interface BudgetSummary {
  budget?: { state: string; value?: { mode?: string; amount_minor?: number } | null }
  cap_minor?: number | null
  cap_unknown_reason?: string | null
  included_categories?: string[]
  paid_included_minor: number
  known_outstanding_minor: number
  unknown_outstanding: string[]
  estimated_pending: { state: string; known_total_minor?: number; known_count?: number; unknown_count?: number; reason?: string | null; items?: CostItem[] }
  remaining_minor: number | null
  complete: boolean
  can_claim_within_hard_budget: boolean
  notes?: string[]
}
export interface WeatherAssumption {
  code: 'weather_rain' | 'weather_hot' | 'weather_severe' | 'weather_unavailable'
  date: string
  detail: string
  warning?: string
  reason?: string
}
export interface CandidateTradeoffOption {
  candidate_id: string
  kind: string
  summary: string
  action_label: string
}
export interface Candidate extends Json {
  candidate_id: string
  job_id: string
  trip_id: string
  status: string
  interest_snapshot_id?: string | null
  is_current_input: boolean
  confirmable: boolean
  budget_summary?: BudgetSummary
  day: { date: string; activities: Activity[]; transfers?: Transfer[] | null }
  days?: PlanDay[]
  weather?: Weather[]
  meals?: PlanMeal[]
  review: { confirmable: boolean; issues: Json[] }
  assumptions: Json[]
  interest_outcomes: Json[]
  costs: Json
  diff?: Partial<PlanDiff>
  tradeoff_options?: CandidateTradeoffOption[]
}
export interface PlanMeal {
  need_id: string
  date: string
  meal: 'breakfast' | 'lunch' | 'dinner'
  satisfied: boolean
  reason_text?: string
}
export interface DiffSlot { date: string; start: number; end: number }
export interface PlanDiff {
  dates: string[]
  unchanged_dates: string[]
  full_trip: boolean
  activities: Record<string, { title: string; before?: DiffSlot; after?: DiffSlot }>
  added: string[]
  removed: string[]
  moved_day: { activity_id: string; from: string; to: string }[]
  time_changed: { activity_id: string; from: Omit<DiffSlot, 'date'>; to: Omit<DiffSlot, 'date'> }[]
  cost_change: { before_known: number; after_known: number; unknown_delta: number; unknown_changed?: boolean }
  soft_tradeoffs: { item_id: string; text?: string }[]
}
export interface AffectedActivity {
  activity_id: string
  reason: string
  minutes?: number
}

export interface Itinerary extends Json {
  itinerary_version_id: string
  source_candidate_id?: string
  version_no: number
  lifecycle: string
  progress_version: number
  date: string
  day: Activity[]
  days?: PlanDay[]
  weather?: Weather[]
  assumptions?: Json[]
  meals?: PlanMeal[]
  transfers?: Transfer[] | null
  affected: AffectedActivity[]
  versions: { version_no: number }[]
}
