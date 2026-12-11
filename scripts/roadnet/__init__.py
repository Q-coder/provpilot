"""roadnet — the base-tier road generator built from matching parts.

Every square metre of pavement belongs to exactly one part (segment, merge,
junction, roundabout); parts meet at ports that carry the same cross-section,
so no part is drawn over another. See docs/ROAD_PARTS.md.
"""
