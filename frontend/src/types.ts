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

export interface ToolTraceItem {
  call_id: string;
  name: string;
  args: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
  latency_ms?: number;
  running?: boolean;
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
