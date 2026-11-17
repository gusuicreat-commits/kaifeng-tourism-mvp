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
export interface CatalogItem {
  item_id: string
  item_type: ItemType
  title: string
  category: string | null
  summary: string | null
  cover: Media | null
  status: Json
  place: { place_id: string; name: string } | null
}
export interface BasketItem {
  item_id: string
  item_type: ItemType
  title: string
  priority: Priority
  rank: number | null
  note: string | null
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
  current_itinerary_version_id: string | null
  needs_interest_confirmation: boolean
  current_interest_snapshot: { snapshot_id: string; created_at: string } | null
  basket: Record<Group, Record<Priority, BasketItem[]>>
  latest_job: { job_id: string; status: string; is_current_input: boolean } | null
}
export type FieldState = 'unset' | 'unlimited' | 'value'
export interface FieldValue {
  state: FieldState
  value: any
  strength: 'hard' | 'soft' | null
}
export interface Requirements {
  revision: number
  fields: Record<string, FieldValue>
  missing_key_requirements: string[]
  needs_recheck: { field: string; reason: string }[]
  open_questions?: Question[]
}
export interface PageContext {
  route: string
  item_id?: string
  date?: string
}
export type OutcomeKind =
  | 'saved'
  | 'proposal'
  | 'question'
  | 'not_applied'
  | 'confirmation_required'
export interface OutcomeLine {
  kind: OutcomeKind
  text: string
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
  status: string
  payload: Json
  premise_status: string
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
export interface Job {
  job_id: string
  trip_id: string
  status: string
  business_result: string | null
  is_current_input: boolean
  cancel_requested: boolean
  result_ref: {
    candidate_id?: string
    conflict_report_id?: string
    needs?: Gap[]
    gaps?: Gap[]
  } | null
  error: { code: string; detail?: string } | null
  events: Json[]
  input: Json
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
  progress?: { state: string; at: string | null; last_event_id: string | null }
}
export interface Transfer {
  from_activity_id?: string | null
  to_activity_id?: string | null
  estimate?: {
    mode?: string | null
    minutes?: number | null
    from_loc?: string | null
    to_loc?: string | null
    source_ref?: {
      note?: string | null
      modes?: Record<string, { distance_m?: number | null }> | null
      departure_basis?: string | null
    } | null
  } | null
}
export interface Candidate extends Json {
  candidate_id: string
  job_id: string
  trip_id: string
  status: string
  is_current_input: boolean
  confirmable: boolean
  day: { date: string; activities: Activity[]; transfers?: Transfer[] | null }
  review: { confirmable: boolean; issues: Json[] }
  assumptions: Json[]
  interest_outcomes: Json[]
  costs: Json
}
export interface Itinerary extends Json {
  itinerary_version_id: string
  version_no: number
  lifecycle: string
  progress_version: number
  date: string
  day: Activity[]
  transfers?: Transfer[] | null
  affected: { activity_id: string; reason: string }[]
  versions: { version_no: number }[]
}
