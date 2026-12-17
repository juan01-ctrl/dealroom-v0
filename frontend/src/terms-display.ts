export const deliverableNames: Record<string, string> = {
  instagram_reel: "Instagram Reel", instagram_story: "Instagram Story",
  stories_set_of_three: "Stories set of three", tiktok_video: "TikTok video",
  youtube_integration: "YouTube integration", youtube_dedicated_video: "Dedicated YouTube video",
  youtube_short: "YouTube Short", twitch_mention: "Twitch mention",
};

export function usd(amount: string) {
  const [major, cents = ""] = amount.split(".");
  return `USD ${major.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${cents.padEnd(2, "0")}`;
}


// Product categories as people say them. Unknown codes fall back to the code with spaces.
const categoryNames: Record<string, string> = {
  alcohol: "Alcohol", beauty: "Beauty", betting: "Betting", betting_casinos: "Betting and casinos",
  beverages: "Beverages", computer_peripherals: "Computer peripherals", consumer_electronics: "Consumer electronics",
  crypto_trading: "Crypto and trading", dietary_supplements: "Dietary supplements", fast_food: "Fast food",
  fitness_apparel: "Fitness apparel", fitness_equipment: "Fitness equipment", food_snacks: "Food and snacks",
  gaming_peripherals: "Gaming peripherals", other: "Other", payday_loans: "Payday loans",
  software_apps: "Software and apps", sports_drinks: "Sports drinks", travel: "Travel",
  fashion: "Fashion",
  jewelry_watches: "Jewelry and watches",
  home_decor: "Home decor",
  furniture: "Furniture",
  kitchenware: "Kitchenware",
  household_care: "Household care",
  pet_supplies: "Pet supplies",
  toys_games: "Toys and board games",
  video_games: "Video games",
  education: "Education",
  books_media: "Books and media",
  automotive: "Automotive",
  outdoor_recreation: "Outdoor recreation",
  arts_crafts: "Arts and crafts",
  events_entertainment: "Events and entertainment",
  restaurants: "Restaurants and cafés",
  telecom: "Telecommunications",
  stationery: "Stationery",
  weight_loss_supplements: "Weight-loss supplements",
};

export function categoryName(code: string | null | undefined) {
  if (!code) return "";
  return categoryNames[code] ?? code.replaceAll("_", " ");
}

const pluralRules = new Intl.PluralRules("en");
/** "1 deal", "3 deals". */
export function count(value: number, one: string, other = `${one}s`) {
  return `${value} ${pluralRules.select(value) === "one" ? one : other}`;
}

/** "2.50" → "2.5×", "3.00" → "3×". */
export function multiple(ratio: string) {
  return `${Number(ratio).toLocaleString("en", { maximumFractionDigits: 2 })}×`;
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
/** "just now", "5 min ago", "2 hours ago", "yesterday", then a date. */
export function ago(iso: string | null | undefined, now = Date.now()) {
  if (!iso) return "";
  const then = Date.parse(iso);
  if (!Number.isFinite(then)) return "";
  const minutes = Math.round((now - then) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return relative.format(-hours, "hour");
  const days = Math.round(hours / 24);
  if (days < 7) return relative.format(-days, "day");
  return new Date(then).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
export function clock(iso: string) {
  return timeFormat.format(new Date(iso));
}

/** "Today", "Yesterday", or a date such as "Thu, Dec 3". */
export function dayLabel(iso: string, now = new Date()) {
  const date = new Date(iso);
  const start = (value: Date) => new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime();
  const days = Math.round((start(now) - start(date)) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return date.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}

/** " · Instagram Reel only" when the paid-usage license covers part of the package. */
export function usageCoverage(codes?: string[] | null): string {
  return codes?.length ? ` · ${codes.map((code) => deliverableNames[code] ?? code).join(", ")} only` : "";
}
