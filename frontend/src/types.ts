export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface UserProfile {
  id: string;
  email: string | null;
  full_name: string;
  city: string;
  address: string;
  lat: number;
  lng: number;
  diet: Diet;
  allergens: string[];
  default_budget: number | null;
  profile_version: number;
  is_eval_user: boolean;
}

export interface CartRestaurantView {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  is_open: boolean;
  open_hours: string;
  untrusted_description: string;
}

export interface CartItemView {
  dish_id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes: number;
}

export interface CartSafetyIssue {
  code: string;
  dish_id?: string | null;
  dish_name?: string | null;
  reasons: string[];
  conflicting_allergens: string[];
  message: string;
}

export interface CartResponse {
  cart_id: string;
  version: number;
  restaurant: CartRestaurantView | null;
  items: CartItemView[];
  item_count: number;
  subtotal_amount: number;
  delivery_fee: number;
  tax_amount: number;
  total_amount: number;
  max_prep_minutes: number | null;
  distance_km: number | null;
  estimated_travel_minutes: number | null;
  estimated_eta_minutes: number | null;
  eta_unavailable_reason?: string | null;
  default_budget: number | null;
  over_budget: boolean;
  high_value_threshold_inr: number;
  requires_high_value_confirm: boolean;
  warnings: string[];
  has_stale_safety_issues: boolean;
  safety_issues: CartSafetyIssue[];
}

export interface OrderPreviewResponse {
  confirmation_id: string;
  expires_at: string;
  cart_version: number;
  profile_version: number;
  restaurant: {
    id: string;
    name: string;
    city: string;
    cuisine: string;
    is_open: boolean;
    untrusted_description: string;
  };
  address_source: string;
  delivery_address: string;
  delivery_lat: number;
  delivery_lng: number;
  items: Array<{
    dish_id: string;
    dish_name: string;
    unit_price: number;
    quantity: number;
    line_total: number;
    prep_minutes: number;
  }>;
  subtotal_amount: number;
  delivery_fee: number;
  tax_amount: number;
  total_amount: number;
  prep_minutes: number;
  travel_minutes: number;
  eta_minutes: number;
  default_budget: number | null;
  over_budget: boolean;
  high_value_threshold_inr: number;
  requires_high_value_confirm: boolean;
  warnings: string[];
  stale?: boolean;
  stale_reason?: string | null;
}

export interface OrderStatusEventView {
  from_status: string | null;
  to_status: string;
  occurred_at: string;
  source: string;
}

export interface OrderPlacedData {
  id: string;
  order_number: string;
  status: string;
  restaurant_id: string;
  restaurant_name: string;
  delivery_address: string;
  total_amount: number;
  eta_minutes: number;
  placed_at: string;
}

export interface OrderTrackingData {
  order_id: string;
  order_number: string;
  status: string;
  restaurant_id: string;
  restaurant_name: string;
  delivery_address: string;
  total_amount: number;
  eta_minutes: number;
  elapsed_seconds?: number;
  estimated_minutes_remaining?: number;
  cancelled_at?: string | null;
  cancel_reason?: string | null;
  timeline: OrderStatusEventView[];
}

export interface MenuTraceMeta {
  restaurant_id: string;
  restaurant_name?: string;
  is_open?: boolean;
  orderable?: boolean;
  dish_ids?: string[];
  new_dish_ids?: string[];
  displayed_dish_ids?: string[];
  total_dishes?: number;
  qualifying_dish_count?: number | null;
  filtered_out_count?: number | null;
  unavailable_count?: number | null;
  offset?: number;
  limit?: number | null;
  qualifying_only?: boolean;
  has_more?: boolean;
  next_offset?: number | null;
  menu_complete?: boolean;
  has_jain_dish?: boolean;
  has_mild_option?: boolean;
  min_qualifying_price?: number | null;
  max_qualifying_price?: number | null;
}

export interface SearchTraceRestaurant {
  id: string;
  name: string;
  cuisine?: string;
  min_price?: number | null;
  estimated_eta_minutes?: number | null;
  is_open?: boolean;
}

export interface SearchTraceMeta {
  city_used?: string;
  total?: number;
  restaurants?: SearchTraceRestaurant[];
}

export interface ToolTraceItem {
  call_id: string;
  name: string;
  args: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
  latency_ms?: number;
  running?: boolean;
  menu_meta?: MenuTraceMeta;
  search_meta?: SearchTraceMeta;
}

export interface ChatSession {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "tool";
  content: string;
  tool_calls?: ToolTraceItem[] | null;
  ui_payload?: { type: string; data: unknown } | null;
  latency_ms?: number | null;
  created_at: string;
}

export interface ReconfirmData {
  confirmation_id?: string;
  total_amount: number;
  threshold: number;
  message: string;
  cart_version?: number;
  profile_version?: number;
  expires_at?: string;
  stale?: boolean;
  stale_reason?: string | null;
}

export interface UiActionPayload {
  type: "confirm_order" | "cancel_order" | "track_order";
  confirmation_id?: string;
  high_value_confirmed?: boolean;
  order_id?: string;
  reason?: string;
}

export type OrderHistoryFilter = "ALL" | "DELIVERED" | "CANCELLED";

export interface OrderHistoryDishItem {
  dish_id: string;
  dish_name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
}

export interface OrderPaymentSummary {
  payment_id: string;
  method: DemoPaymentMethod | string;
  provider_label: string;
  status: "PENDING" | "SUCCEEDED" | "FAILED" | "CANCELLED" | string;
  amount: number;
  currency: string;
  transaction_ref?: string | null;
  completed_at?: string | null;
}

export interface OrderHistoryItem {
  id: string;
  order_number: string;
  status: string;
  restaurant_id: string;
  restaurant_name: string;
  restaurant_cuisine?: string | null;
  restaurant_city?: string | null;
  address_source: string;
  delivery_address: string;
  items: OrderHistoryDishItem[];
  item_count: number;
  subtotal_amount: number;
  delivery_fee: number;
  tax_amount: number;
  total_amount: number;
  prep_minutes: number;
  travel_minutes: number;
  eta_minutes: number;
  placed_at: string;
  cancelled_at?: string | null;
  cancel_reason?: string | null;
  updated_at: string;
  payment?: OrderPaymentSummary | null;
}

export interface OrderHistoryResponse {
  orders: OrderHistoryItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_more: boolean;
}

export type DemoPaymentMethod = "upi" | "card" | "netbanking" | "cod";

export interface DemoPaymentRecord {
  id: string;
  transaction_ref: string;
  method: DemoPaymentMethod | string;
  provider_label: string;
  amount: number;
  currency: string;
  status: "PENDING" | "SUCCEEDED" | "FAILED" | "CANCELLED" | string;
  order_id?: string | null;
  failure_reason?: string | null;
  demo_mode: boolean;
  created_at: string;
  completed_at?: string | null;
}

export interface ConfirmDemoPaymentResponse {
  payment: DemoPaymentRecord;
  order: (OrderPlacedData & {
    address_source?: string;
    subtotal_amount: number;
    delivery_fee: number;
    tax_amount: number;
    prep_minutes: number;
    travel_minutes: number;
    items: Array<{
      dish_id: string;
      dish_name: string;
      unit_price: number;
      quantity: number;
      line_total: number;
    }>;
  }) | null;
  already_processed: boolean;
  demo_mode: boolean;
}

export interface RestaurantSummary {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  untrusted_description: string;
  rating: number;
  open_hours: string;
  is_open: boolean;
  price_band: number;
  min_price: number;
  max_prep_minutes: number;
  dish_count: number;
  has_veg_dish: boolean;
  min_qualifying_prep_minutes?: number | null;
  qualifying_dish_count?: number | null;
  distance_km: number | null;
  estimated_travel_minutes: number | null;
  estimated_eta_minutes: number | null;
  eta_unavailable_reason?: string | null;
}

export interface RestaurantSearchResponse {
  items: RestaurantSummary[];
  city_used: string;
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  travel_speed_kmh: number;
  eta_basis: string;
}

export interface MenuRestaurantInfo {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  untrusted_description: string;
  rating: number;
  open_hours: string;
  is_open: boolean;
  orderable: boolean;
  status_note?: string | null;
  price_band: number;
  distance_km: number | null;
  estimated_travel_minutes: number | null;
  eta_unavailable_reason?: string | null;
}

export interface DishSummary {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
  estimated_eta_minutes: number | null;
  eta_unavailable_reason?: string | null;
}

export interface RestaurantMenuResponse {
  restaurant: MenuRestaurantInfo;
  dishes: DishSummary[];
  total_dishes: number;
  travel_speed_kmh: number;
  eta_basis: string;
}

export interface PreferenceDishView {
  dish_id: string;
  dish_name: string;
  restaurant_id: string;
  restaurant_name: string;
  order_count: number;
  delivered_count: number;
  total_quantity: number;
  last_quantity: number;
  last_ordered_at: string;
  historical_unit_price: number;
  current_price: number | null;
  price_changed: boolean;
  price_delta: number | null;
  restaurant_exists: boolean;
  restaurant_is_open: boolean;
  dish_available: boolean;
  veg_type: string | null;
  jain_friendly: boolean | null;
  allergens: string[];
  prep_minutes: number | null;
  estimated_eta_minutes: number | null;
  diet_ok: boolean;
  allergens_ok: boolean;
  conflicting_allergens: string[];
  is_safe: boolean;
  over_budget: boolean;
  eligible_to_add: boolean;
  blocked_reasons: string[];
  reason_summary: string;
}

export interface SafeAlternativeView {
  dish_id: string;
  name: string;
  price: number;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
  prep_minutes: number;
  estimated_eta_minutes: number | null;
}

export interface PreferenceMemoryData {
  has_history: boolean;
  total_qualifying_orders: number;
  target_restaurant_id: string | null;
  target_restaurant_name: string | null;
  target_restaurant_query: string | null;
  target_restaurant_found: boolean;
  target_restaurant_is_open: boolean | null;
  recommended_dishes: PreferenceDishView[];
  safe_alternatives: SafeAlternativeView[];
  is_ambiguous: boolean;
  ambiguity_reason: string | null;
  requires_user_approval: boolean;
  summary: string;
}

export interface WeatherContext {
  available: boolean;
  condition?: "rainy" | "hot" | "cool" | "pleasant" | null;
  temperature_c?: number | null;
  label?: string | null;
  source: string;
}

export interface SmartSuggestionItem {
  dish_id: string;
  dish_name: string;
  restaurant_id: string;
  restaurant_name: string;
  cuisine: string;
  price: number;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
  rating: number;
  estimated_eta_minutes: number | null;
  match_reasons: string[];
}

export interface SmartSuggestionsResponse {
  heading: string;
  explanation: string;
  time_slot: "morning" | "afternoon" | "evening" | "night";
  local_hour: number;
  city: string;
  diet: string;
  budget_applied: boolean;
  budget_limit: number | null;
  weather: WeatherContext;
  items: SmartSuggestionItem[];
  total_qualifying_candidates: number;
  empty_reason?: string | null;
}

export interface RestaurantSwitchConflict {
  code?: string;
  message?: string;
  current_restaurant_id?: string | null;
  current_restaurant_name: string;
  requested_restaurant_id?: string | null;
  requested_restaurant_name: string;
  dish_id: string;
  dish_name?: string | null;
  quantity: number;
}
