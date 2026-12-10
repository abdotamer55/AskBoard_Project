<!-- owner: A | three cards in the same format as data/cards/<ID>.md, so lanes B
     and C can build against real cards before the whole set lands.
     These are copies of data/cards/HS-001.md, HS-004.md and HS-005.md: same
     numbers, same recipes, nothing rewritten. Each block starts with a card marker
     comment line; split on that line to get one card per block.
     The numbers come from data/egypt_houses.csv, not from a demo dashboard.
-->

<!-- card -->
---
id: HS-001
project: egypt_houses
page: Overview
metric: median_price_egp
date_range: listing snapshot, the extract has no listing date column
source: Egypt_Houses_Price / data/Egypt_Houses_Cleaned.csv / Overview / KPI "Median asking price"
dimensions: []
recipe:
  table: data/egypt_houses.csv
  agg: median
  value: Price
  filters: {}
  group_by: []
---

## Statement
Across the 25,111 listings in the extract, the median asking price is 2,750,000 EGP while the mean is 4,379,581 EGP, 59% higher, so the distribution is right-skewed and the median is the honest headline.

## Evidence
- Median asking price, all listings: 2,750,000 EGP
- Mean asking price, all listings: 4,379,581 EGP
- Listings in the extract: 25,111
- Mean premium over the median: +59%
- Listings above 5,000,000 EGP: 29.2%

## Method
Median and mean of Price over every row of data/egypt_houses.csv with no filter (the recipe below is the median; the mean is the same query with agg=mean). No rows excluded. The extract carries no listing date, so this is one snapshot, not a time series.

## So what
Quote the median: half the market asks 2,750,000 EGP or less, and the 4,379,581 mean is pulled up by villas and penthouses. A budget built on the mean overshoots by about 1,630,000 EGP.

## Statement (AR)
على 25,111 وحدة في الملف، وسيط سعر الطلب 2,750,000 EGP والمتوسط 4,379,581 EGP، أي أعلى بنسبة 59%، فالتوزيع مائل لليمين والوسيط هو الرقم الأمين.

## Evidence (AR)
- وسيط سعر الطلب لكل الوحدات: 2,750,000 EGP
- متوسط سعر الطلب لكل الوحدات: 4,379,581 EGP
- عدد الوحدات في الملف: 25,111
- زيادة المتوسط عن الوسيط: +59%
- وحدات فوق 5,000,000 EGP: 29.2%

## So what (AR)
اتكلم بالوسيط: نص السوق بيطلب 2,750,000 EGP أو أقل، والمتوسط 4,379,581 اترفع بسبب الفيلل والبنتهاوس. أي ميزانية مبنية على المتوسط بتبقى زيادة بحوالي 1,630,000 EGP.

<!-- card -->
---
id: HS-004
project: egypt_houses
page: Listings
metric: unit_type_share_pct
date_range: listing snapshot, the extract has no listing date column
source: Egypt_Houses_Price / data/Egypt_Houses_Cleaned.csv / Listings / donut "Unit type mix"
dimensions: [Type]
recipe:
  table: data/egypt_houses.csv
  agg: share
  value: Type
  filters: {Type: Apartment}
  base_filters: {}
  group_by: []
---

## Statement
Apartments are 32.0% of the 25,111 listings and chalets another 23.7%, while stand-alone villas are only 18.3%, so this is an apartment and chalet market, not a villa market.

## Evidence
- Apartments: 8,026 listings, 32.0%
- Chalets: 5,956 listings, 23.7% (same recipe, filter Type=Chalet)
- Stand-alone villas: 4,583 listings, 18.3% (same recipe, filter Type=Stand Alone Villa)
- Town houses: 2,889 listings, 11.5% (same recipe, filter Type=Town House)
- Twin houses: 2,153 listings, 8.6% (same recipe, filter Type=Twin House)
- Total listings: 25,111

## Method
Share of rows with the type filter over all rows of the table (recipe below: agg=share, value=Type, filter Type=Apartment, base_filters empty so the denominator is the whole table). Each other line is the same recipe with the type filter changed. Stand-alone villas, twin houses and town houses are counted as three separate types.

## So what
A "villa market" framing is wrong: two thirds of what is for sale is an apartment, a chalet, a town house or a twin house. Any price-per-metre claim needs the type filter, or it compares unlike things.

## Statement (AR)
الشقق بتمثل 32.0% من 25,111 وحدة معروضة، والشاليهات 23.7% كمان، والفيلل المستقلة 18.3% بس، يعني السوق سوق شقق وشاليهات مش سوق فيلل.

## Evidence (AR)
- شقق: 8,026 وحدة، 32.0%
- شاليهات: 5,956 وحدة، 23.7% (نفس الوصفة، فلتر Type=Chalet)
- فيلل مستقلة: 4,583 وحدة، 18.3% (نفس الوصفة، فلتر Type=Stand Alone Villa)
- تاون هاوس: 2,889 وحدة، 11.5% (نفس الوصفة، فلتر Type=Town House)
- توين هاوس: 2,153 وحدة، 8.6% (نفس الوصفة، فلتر Type=Twin House)
- إجمالي الوحدات: 25,111

## So what (AR)
كلام "سوق فيلل" مش دقيق: تلتين المعروض شقق وشاليهات وتاون وتوين. أي كلام عن سعر المتر لازم معاه نوع الوحدة، وإلا بيقارن حاجات مختلفة.

<!-- card -->
---
id: HS-005
project: egypt_houses
page: Pricing
metric: median_price_egp
date_range: listing snapshot, the extract has no listing date column
source: Egypt_Houses_Price / data/Egypt_Houses_Cleaned.csv / Pricing / KPI "Median asking price by payment option"
dimensions: [Payment_Option]
recipe:
  table: data/egypt_houses.csv
  agg: median
  value: Price
  filters: {Payment_Option: Cash}
  group_by: []
---

## Statement
Cash-only listings ask a median 3,800,000 EGP against 3,000,000 EGP for installment-only listings, a 27% premium for paying cash.

## Evidence
- Cash only: 3,800,000 EGP, on 8,794 listings, 35.0% of the table
- Installment only: 3,000,000 EGP, on 3,629 listings, 14.5% (same recipe, filter Payment_Option=Installment)
- Cash premium: +800,000 EGP, which is +27%
- Listings open to both: 9,863, 39.3% (same recipe with agg=share, filter Payment_Option=Cash or Installment)

## Method
Median of Price with Payment_Option = Cash in the recipe below; the installment line is the same query with the filter changed, and the two shares are the same table with agg=share. The two groups are different mixes of type and city, so this is a gap between asking prices, not one unit priced two ways.

## So what
Cash is not buying a discount here: the cash group's median is 800,000 EGP higher, so cash listings are bigger units. Before claiming a cash discount, compare one unit's cash and installment price, not the two medians.

## Statement (AR)
الوحدات الكاش بس وسيط سعرها 3,800,000 EGP مقابل 3,000,000 EGP للوحدات بالتقسيط بس، يعني علاوة 27% للدفع كاش.

## Evidence (AR)
- كاش بس: 3,800,000 EGP، على 8,794 وحدة، 35.0% من الجدول
- تقسيط بس: 3,000,000 EGP، على 3,629 وحدة، 14.5% (نفس الوصفة، فلتر Payment_Option=Installment)
- علاوة الكاش: +800,000 EGP، يعني +27%
- وحدات بتقبل الاتنين: 9,863، 39.3% (نفس الوصفة بـagg=share، فلتر Payment_Option=Cash or Installment)

## So what (AR)
الكاش هنا مش بياخد خصم: وسيط مجموعة الكاش أعلى بـ800,000 EGP، يعني وحداتهم أكبر. قبل ما تقول في خصم كاش، قابل سعر الكاش بالتقسيط لنفس الوحدة، مش وسيطين مختلفين.
