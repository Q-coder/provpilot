#include "drive_mode.h"

#include <godot_cpp/classes/file_access.hpp>
#include <godot_cpp/classes/json.hpp>
#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/core/math.hpp>
#include <godot_cpp/variant/transform3d.hpp>
#include <godot_cpp/variant/utility_functions.hpp>

#include <algorithm>
#include <cmath>
#include <functional>
#include <queue>

#include "geo.h"
#include "geo_frame.h"
#include "jsbgodot.h"
#include "key_bindings.h"
#include "world_scenery.h"

using namespace godot;

namespace jsbgodot
{

void DriveMode::_bind_methods()
{
	ClassDB::bind_method(D_METHOD("register_nodes", "ac_node", "world", "speed_label", "altitude_label", "vspeed_label", "throttle_label", "heading_label", "heading_deg_label"), &DriveMode::register_nodes);
	ClassDB::bind_method(D_METHOD("configure", "params"), &DriveMode::configure);
	ClassDB::bind_method(D_METHOD("arm", "jsb"), &DriveMode::arm);
	ClassDB::bind_method(D_METHOD("disengage", "jsb"), &DriveMode::disengage);
	ClassDB::bind_method(D_METHOD("load_rail_graph", "files"), &DriveMode::load_rail_graph);
	ClassDB::bind_method(D_METHOD("arm_train", "jsb"), &DriveMode::arm_train);
	ClassDB::bind_method(D_METHOD("is_train"), &DriveMode::is_train);
	ClassDB::bind_method(D_METHOD("get_car_transform", "behind_m", "bogie_m"), &DriveMode::get_car_transform);
	ClassDB::bind_method(D_METHOD("set_train_behind", "m"), &DriveMode::set_train_behind);
	ClassDB::bind_method(D_METHOD("route_to", "goal_tracks", "name"), &DriveMode::route_to);
	ClassDB::bind_method(D_METHOD("get_route_points"), &DriveMode::get_route_points);
	ClassDB::bind_method(D_METHOD("get_route_goal"), &DriveMode::get_route_goal);
	ClassDB::bind_method(D_METHOD("get_rail_track"), &DriveMode::get_rail_track);
	ClassDB::bind_method(D_METHOD("update", "delta", "jsb", "rebase_cooldown", "joy_steer", "joy_accelerate", "joy_brake", "joy_handbrake"), &DriveMode::update, DEFVAL(0.0), DEFVAL(0.0), DEFVAL(0.0), DEFVAL(false));
	ClassDB::bind_method(D_METHOD("is_active"), &DriveMode::is_active);
	ClassDB::bind_method(D_METHOD("is_armed"), &DriveMode::is_armed);
	ClassDB::bind_method(D_METHOD("place", "jsb", "rebase_cooldown"), &DriveMode::place);
	ClassDB::bind_method(D_METHOD("step", "delta", "throttle", "brake", "steer", "handbrake"), &DriveMode::step);
	ClassDB::bind_method(D_METHOD("apply_pose"), &DriveMode::apply_pose);
	ClassDB::bind_method(D_METHOD("capture_pose"), &DriveMode::capture_pose);
	ClassDB::bind_method(D_METHOD("get_speed_kmh"), &DriveMode::get_speed_kmh);
	ClassDB::bind_method(D_METHOD("get_heading_deg"), &DriveMode::get_heading_deg);
	ClassDB::bind_method(D_METHOD("get_steer_deg"), &DriveMode::get_steer_deg);
	ClassDB::bind_method(D_METHOD("get_lv95"), &DriveMode::get_lv95);
	ClassDB::bind_method(D_METHOD("set_lv95", "e", "n"), &DriveMode::set_lv95);
	ClassDB::bind_method(D_METHOD("set_heading_deg", "heading_deg"), &DriveMode::set_heading_deg);
}

DriveMode::DriveMode()
{
}

void DriveMode::register_nodes(Node3D *p_ac_node, Object *p_world,
		Label *p_speed, Label *p_altitude, Label *p_vspeed, Label *p_throttle, Label *p_heading, Label *p_heading_deg)
{
	ac_node = p_ac_node;
	world = Object::cast_to<WorldScenery>(p_world);
	speed_label = p_speed;
	altitude_label = p_altitude;
	vspeed_label = p_vspeed;
	throttle_label = p_throttle;
	heading_label = p_heading;
	heading_deg_label = p_heading_deg;
}

void DriveMode::configure(const Dictionary &p)
{
	wheelbase_m = MAX(0.5, (double)p.get("wheelbase_m", wheelbase_m));
	track_m = MAX(0.3, (double)p.get("track_m", track_m));
	max_speed = MAX(1.0, (double)p.get("max_speed_kmh", max_speed * 3.6)) / 3.6;
	max_reverse = MAX(0.5, (double)p.get("max_reverse_kmh", max_reverse * 3.6)) / 3.6;
	accel = MAX(0.1, (double)p.get("accel_mps2", accel));
	brake_decel = MAX(0.1, (double)p.get("brake_mps2", brake_decel));
	max_steer_deg = CLAMP((double)p.get("max_steer_deg", max_steer_deg), 5.0, 60.0);
	steer_rate_deg_s = MAX(10.0, (double)p.get("steer_rate_deg_s", steer_rate_deg_s));
	clearance_m = (double)p.get("clearance_m", clearance_m);
	length_m = MAX(1.0, (double)p.get("length_m", length_m));
	lat_accel_max = MAX(1.0, (double)p.get("lat_accel_mps2", lat_accel_max));
	// steel on steel rolls far more easily than a tyre
	rolling = String(p.get("kind", "")) == "train" ? 0.03 : 0.4;
	// air drag such that full throttle tops out a little above the limit
	// (the limit itself is a clamp): terminal speed 1.1 x max_speed
	aero = MAX(0.0, accel - rolling) / ((1.1 * max_speed) * (1.1 * max_speed));
}

// ── train ───────────────────────────────────────────────────────────────────

bool DriveMode::load_rail_graph(const PackedStringArray &files)
{
	const String key = String(",").join(files);
	if (key == rail_key && !rail.empty())
		return true;
	rail.clear();
	rail_next.clear();
	rail_straight.clear();
	rail_index.clear();
	rail_succ.clear();
	rail_cost.clear();
	rail_dist.clear();
	rail_goal.clear();
	route_name = "";
	rail_key = key;
	for (int f = 0; f < files.size(); f++)
	{
		if (!FileAccess::file_exists(files[f]))
			continue;
		const Variant parsed = JSON::parse_string(FileAccess::get_file_as_string(files[f]));
		if (parsed.get_type() != Variant::DICTIONARY)
			continue;
		const Dictionary doc = parsed;
		const Dictionary tracks = doc.get("tracks", Dictionary());
		std::unordered_map<int, int> &index = rail_index;
		const Array ids = tracks.keys();
		for (int i = 0; i < ids.size(); i++)
		{
			const Array pts = Dictionary(tracks[ids[i]]).get("pts", Array());
			if (pts.size() < 2)
				continue;
			RailTrack t;
			t.id = String(ids[i]).to_int();
			double cum = 0.0;
			for (int k = 0; k < pts.size(); k++)
			{
				const Array p = pts[k];
				if (p.size() < 3)
					continue;
				const double pe = p[0], pn = p[1], pz = p[2];
				if (!t.e.empty())
					cum += std::hypot(pe - t.e.back(), pn - t.n.back());
				t.e.push_back(pe);
				t.n.push_back(pn);
				t.z.push_back(pz);
				t.cum.push_back(cum);
			}
			if (t.e.size() < 2)
				continue;
			index[t.id] = (int)rail.size();
			rail.push_back(std::move(t));
		}
		for (int which = 0; which < 2; which++)
		{
			const Dictionary table = doc.get(which == 0 ? "next" : "straight", Dictionary());
			std::unordered_map<int64_t, int64_t> &dst = which == 0 ? rail_next : rail_straight;
			const Array keys = table.keys();
			for (int i = 0; i < keys.size(); i++)
			{
				const PackedStringArray from = String(keys[i]).split(":");
				const Array to = table[keys[i]];
				if (from.size() != 2 || to.size() != 2)
					continue;
				const auto a = index.find(from[0].to_int());
				const auto b = index.find((int)to[0]);
				if (a == index.end() || b == index.end())
					continue;
				dst[(int64_t)a->second * 2 + from[1].to_int()] = (int64_t)b->second * 2 + (int)to[1];
			}
		}
		// routing data (tracks.json schema 2)
		rail_succ.resize(rail.size() * 2);
		rail_cost.resize(rail.size() * 2, 0.0);
		const Dictionary succ = doc.get("succ", Dictionary());
		const Array skeys = succ.keys();
		for (int i = 0; i < skeys.size(); i++)
		{
			const PackedStringArray from = String(skeys[i]).split(":");
			const auto a = from.size() == 2 ? index.find(from[0].to_int()) : index.end();
			if (a == index.end())
				continue;
			const Array list = succ[skeys[i]];
			for (int k = 0; k < list.size(); k++)
			{
				const Array to = list[k];
				const auto b = to.size() == 2 ? index.find((int)to[0]) : index.end();
				if (b != index.end())
					rail_succ[(size_t)a->second * 2 + from[1].to_int()].push_back((int64_t)b->second * 2 + (int)to[1]);
			}
		}
		const Dictionary cost = doc.get("cost", Dictionary());
		const Array ckeys = cost.keys();
		for (int i = 0; i < ckeys.size(); i++)
		{
			const auto a = index.find(String(ckeys[i]).to_int());
			const Array cc = cost[ckeys[i]];
			if (a != index.end() && cc.size() == 2)
			{
				rail_cost[(size_t)a->second * 2] = cc[0];
				rail_cost[(size_t)a->second * 2 + 1] = cc[1];
			}
		}
		route_name = doc.get("goal", "");
	}
	UtilityFunctions::print(vformat("DriveMode: rail graph with %d tracks, %d switch settings", (int64_t)rail.size(), (int64_t)rail_next.size()));
	return !rail.empty();
}

bool DriveMode::route_to(const PackedInt32Array &goal_tracks, const String &name)
{
	const size_t n = rail.size() * 2;
	if (n == 0 || rail_succ.size() != n)
		return false;
	bool any = false;
	for (const auto &s : rail_succ)
		any = any || !s.empty();
	if (!any)
		return false;
	std::vector<double> dist(n, INFINITY);
	std::vector<char> goal(rail.size(), 0);
	typedef std::pair<double, int64_t> Item;
	std::priority_queue<Item, std::vector<Item>, std::greater<Item>> heap;
	for (int i = 0; i < goal_tracks.size(); i++)
	{
		const auto it = rail_index.find(goal_tracks[i]);
		if (it == rail_index.end())
			continue;
		goal[it->second] = 1;
		for (int d = 0; d < 2; d++)
		{
			dist[(size_t)it->second * 2 + d] = 0.0;
			heap.push(Item(0.0, (int64_t)it->second * 2 + d));
		}
	}
	if (heap.empty())
		return false;
	std::vector<std::vector<int64_t>> pred(n);
	for (size_t s = 0; s < n; s++)
		for (int64_t t : rail_succ[s])
			pred[(size_t)t].push_back((int64_t)s);
	while (!heap.empty())
	{
		const Item top = heap.top();
		heap.pop();
		if (top.first > dist[(size_t)top.second])
			continue;
		const double nd = top.first + rail_cost[(size_t)top.second];
		for (int64_t p : pred[(size_t)top.second])
		{
			if (nd < dist[(size_t)p])
			{
				dist[(size_t)p] = nd;
				heap.push(Item(nd, p));
			}
		}
	}
	rail_next.clear();
	for (size_t s = 0; s < n; s++)
	{
		if (rail_succ[s].empty())
			continue;
		int64_t best = rail_succ[s][0]; // straight on where nothing leads to the goal
		double bc = INFINITY;
		for (int64_t t : rail_succ[s])
		{
			const double c = dist[(size_t)t] + rail_cost[(size_t)t];
			if (c < bc)
			{
				bc = c;
				best = t;
			}
		}
		rail_next[(int64_t)s] = best;
	}
	rail_dist = dist;
	rail_goal = goal;
	route_name = name;
	UtilityFunctions::print(vformat("DriveMode: switches set towards %s (%d goal tracks)", name, goal_tracks.size()));
	return true;
}

PackedVector2Array DriveMode::get_route_points() const
{
	PackedVector2Array out;
	if (tr < 0)
		return out;
	int t = tr, d = tdir;
	for (int guard = 0; guard < 800; guard++)
	{
		const RailTrack &r = rail[t];
		const int np = (int)r.e.size();
		for (int k = 0; k < np; k++)
		{
			const int i = d == 0 ? k : np - 1 - k;
			if (guard == 0 && ((d == 0 && r.cum[i] < ts) || (d == 1 && r.cum[i] > ts)))
				continue; // behind the train
			out.push_back(Vector2(r.e[i], r.n[i]));
		}
		if (guard > 0 && !rail_goal.empty() && rail_goal[t])
			break;
		const auto it = rail_next.find((int64_t)t * 2 + d);
		if (it == rail_next.end())
			break;
		t = (int)(it->second / 2);
		d = (int)(it->second % 2);
	}
	return out;
}

void DriveMode::arm_train(Object *p_jsb)
{
	arm(p_jsb);
	train = true;
	tr = -1;
}

// Move (t, s, d) by ds >= 0 metres in its direction d through the nodes.
// False at the end of the line (the state then stands at the track's end).
// The state `dist` metres behind the locomotive's middle along the way it
// came (the trail; beyond it every switch straight on). d = the direction
// of travel there. False past the end of the line.
bool DriveMode::rail_behind(double dist, int &t, double &s, int &d, int *trail_idx) const
{
	t = tr;
	s = ts;
	d = tdir;
	int idx = (int)trail.size() - 1;
	for (int guard = 0; guard < 256; guard++)
	{
		const double len = rail[t].cum.back();
		const double room = d == 0 ? s : len - s; // back to where the track was entered
		if (dist <= room)
		{
			s += d == 0 ? -dist : dist;
			if (trail_idx != nullptr)
				*trail_idx = idx;
			return true;
		}
		dist -= room;
		if (idx > 0)
		{
			idx--;
			t = (int)(trail[idx] / 2);
			d = (int)(trail[idx] % 2);
		}
		else
		{
			idx = -1;
			const auto it = rail_straight.find((int64_t)t * 2 + (d ^ 1));
			if (it == rail_straight.end())
			{
				s = d == 0 ? 0.0 : len;
				if (trail_idx != nullptr)
					*trail_idx = idx;
				return false;
			}
			t = (int)(it->second / 2);
			d = (int)(it->second % 2) ^ 1;
		}
		s = d == 0 ? rail[t].cum.back() : 0.0;
	}
	return false;
}

Transform3D DriveMode::get_car_transform(double behind_m, double bogie_m) const
{
	if (tr < 0 || rail.empty())
		return Transform3D();
	int tf, df, tb, db;
	double sf, sb;
	rail_behind(MAX(0.0, behind_m - bogie_m * 0.5), tf, sf, df);
	rail_behind(behind_m + bogie_m * 0.5, tb, sb, db);
	double fe, fn, fz, be, bn, bz;
	rail_point(tf, sf, fe, fn, fz);
	rail_point(tb, sb, be, bn, bz);
	const double ce = (fe + be) * 0.5, cn = (fn + bn) * 0.5;
	const double run = std::hypot(fe - be, fn - bn);
	double hd = heading_deg, pt = 0.0;
	if (run > 0.5)
	{
		hd = Math::fposmod(Math::rad_to_deg(std::atan2(fe - be, fn - bn)) - grid_offset_deg, 360.0);
		pt = std::atan2(fz - bz, run);
	}
	Transform3D xf = WorldScenery::ac_transform_at(ce, cn, (fz + bz) * 0.5 + RAIL_TOP_DRAWN_M, hd, Vector3(1, 1, 1));
	xf.basis = xf.basis * Basis(Vector3(1, 0, 0), -pt);
	return xf;
}

bool DriveMode::rail_advance(int &t, double &s, int &d, double ds, bool goal, std::vector<int64_t> *entered) const
{
	for (int guard = 0; guard < 256; guard++)
	{
		const double len = rail[t].cum.back();
		const double room = d == 0 ? len - s : s;
		if (ds <= room)
		{
			s += d == 0 ? ds : -ds;
			return true;
		}
		ds -= room;
		const std::unordered_map<int64_t, int64_t> &table = goal ? rail_next : rail_straight;
		auto it = table.find((int64_t)t * 2 + d);
		if (it == table.end() && goal)
		{
			it = rail_straight.find((int64_t)t * 2 + d);
			if (it == rail_straight.end())
			{
				s = d == 0 ? len : 0.0;
				return false;
			}
		}
		else if (it == table.end())
		{
			s = d == 0 ? len : 0.0;
			return false;
		}
		t = (int)(it->second / 2);
		d = (int)(it->second % 2);
		s = d == 0 ? 0.0 : rail[t].cum.back();
		if (entered != nullptr)
			entered->push_back(it->second);
	}
	return false;
}

void DriveMode::rail_point(int t, double s, double &pe, double &pn, double &pz) const
{
	const RailTrack &r = rail[t];
	s = CLAMP(s, 0.0, r.cum.back());
	size_t i = std::upper_bound(r.cum.begin(), r.cum.end(), s) - r.cum.begin();
	i = MIN(MAX(i, (size_t)1), r.cum.size() - 1);
	const double span = r.cum[i] - r.cum[i - 1];
	const double f = span > 1e-9 ? (s - r.cum[i - 1]) / span : 0.0;
	pe = r.e[i - 1] + (r.e[i] - r.e[i - 1]) * f;
	pn = r.n[i - 1] + (r.n[i] - r.n[i - 1]) * f;
	pz = r.z[i - 1] + (r.z[i] - r.z[i - 1]) * f;
}

// The track point nearest to (e, n), facing the way the node looks.
bool DriveMode::snap_to_rail()
{
	double best = 1e18;
	double tang_e = 0.0, tang_n = 1.0;
	for (size_t t = 0; t < rail.size(); t++)
	{
		const RailTrack &r = rail[t];
		for (size_t i = 0; i + 1 < r.e.size(); i++)
		{
			const double dx = r.e[i + 1] - r.e[i], dy = r.n[i + 1] - r.n[i];
			const double l2 = dx * dx + dy * dy;
			if (l2 < 1e-9)
				continue;
			const double f = CLAMP(((e - r.e[i]) * dx + (n - r.n[i]) * dy) / l2, 0.0, 1.0);
			const double d2 = (e - r.e[i] - dx * f) * (e - r.e[i] - dx * f) + (n - r.n[i] - dy * f) * (n - r.n[i] - dy * f);
			if (d2 < best)
			{
				best = d2;
				tr = (int)t;
				ts = r.cum[i] + std::sqrt(l2) * f;
				tang_e = dx;
				tang_n = dy;
			}
		}
	}
	if (tr < 0)
		return false;
	const double gh = Math::deg_to_rad(heading_deg + grid_offset_deg);
	tdir = (std::sin(gh) * tang_e + std::cos(gh) * tang_n) >= 0.0 ? 0 : 1;
	// with a goal the train looks the way that leads there
	if (rail_dist.size() == rail.size() * 2)
	{
		const double d0 = rail_dist[(size_t)tr * 2], d1 = rail_dist[(size_t)tr * 2 + 1];
		if (d0 != d1 && (std::isfinite(d0) || std::isfinite(d1)))
			tdir = d0 < d1 ? 0 : 1;
		if (!std::isfinite(d0) && !std::isfinite(d1) && !(tr < (int)rail_goal.size() && rail_goal[tr]))
			UtilityFunctions::push_warning(vformat("DriveMode: no way from track %d to %s; every switch stays straight on", rail[tr].id, route_name));
	}
	trail.clear();
	trail.push_back((int64_t)tr * 2 + tdir);
	// the whole train stands on the track: at a terminus the locomotive moves up until its last coach clears the buffer stop
	for (int k = 0; k < 80; k++)
	{
		int t, d;
		double s;
		if (rail_behind(MAX(length_m * 0.5, train_behind_m) + 2.5, t, s, d))
			break;
		if (!rail_advance(tr, ts, tdir, 5.0, true, &trail))
			break;
	}
	UtilityFunctions::print(vformat("=== TRAIN on track %d, %.0f m from the spawn point ===", rail[tr].id, std::sqrt(best)));
	return true;
}

void DriveMode::move_train(double delta)
{
	if (tr < 0)
		return;
	const double dist = speed * delta;
	if (dist > 0.0)
	{
		// the buffers stop at the end of the line (a buffer stop, the last metre of track)
		int t = tr, d = tdir;
		double s = ts;
		if (!rail_advance(t, s, d, dist + length_m * 0.5 + 2.0, true))
		{
			speed = 0.0;
			return;
		}
		rail_advance(tr, ts, tdir, dist, true, &trail);
		if (trail.size() > 600)
			trail.erase(trail.begin(), trail.begin() + 200);
	}
	else if (dist < 0.0)
	{
		// backing up: the way it came (the wagons are on it), the last wagon's buffers stop at the end
		int t, d, idx = 0;
		double s;
		if (!rail_behind(-dist + MAX(length_m * 0.5, train_behind_m) + 2.0, t, s, d))
		{
			speed = 0.0;
			return;
		}
		rail_behind(-dist, t, s, d, &idx);
		tr = t;
		ts = s;
		tdir = d;
		if (idx >= 0)
			trail.resize((size_t)idx + 1);
		else
		{
			trail.clear();
			trail.push_back((int64_t)tr * 2 + tdir);
		}
	}
}

// The locomotive stands on its two bogie pivots, half a wheelbase before
// and behind its centre along the track.
void DriveMode::apply_pose_train()
{
	if (ac_node == nullptr || tr < 0)
		return;
	int tf = tr, df = tdir, tb = tr, db = tdir;
	double sf = ts, sb = ts;
	rail_advance(tf, sf, df, wheelbase_m * 0.5, true);
	rail_behind(wheelbase_m * 0.5, tb, sb, db);
	double fe, fn, fz, be, bn, bz;
	rail_point(tf, sf, fe, fn, fz);
	rail_point(tb, sb, be, bn, bz);
	e = (fe + be) * 0.5;
	n = (fn + bn) * 0.5;
	h = (fz + bz) * 0.5 + RAIL_TOP_DRAWN_M;
	const double run = std::hypot(fe - be, fn - bn);
	if (run > 0.5)
	{
		const Vector2 ll = Geo::lv95_to_wgs84(e, n);
		grid_offset_deg = Geo::lv95_grid_convergence_deg(ll.x, ll.y);
		heading_deg = Math::fposmod(Math::rad_to_deg(std::atan2(fe - be, fn - bn)) - grid_offset_deg, 360.0);
		pitch = std::atan2(fz - bz, run);
	}
	roll = 0.0;
	Transform3D xf = WorldScenery::ac_transform_at(e, n, h + clearance_m, heading_deg, Vector3(1, 1, 1));
	xf.basis = xf.basis * Basis(Vector3(1, 0, 0), -pitch);
	xf.basis = xf.basis * Basis::from_scale(ac_node->get_scale());
	ac_node->set_global_transform(xf);
}

void DriveMode::arm(Object *p_jsb)
{
	train = false;
	armed = true;
	active = false;
	speed = 0.0;
	steer_deg = 0.0;
	pitch = roll = 0.0;
	JSBGodot *fdm = Object::cast_to<JSBGodot>(p_jsb);
	if (fdm != nullptr)
		fdm->set_slew_mode(true);
}

void DriveMode::disengage(Object *p_jsb)
{
	if (active)
	{
		UtilityFunctions::print("=== DRIVE MODE OFF ===");
		if (heading_deg_label != nullptr)
			heading_deg_label->set_text("");
	}
	armed = false;
	active = false;
	(void)p_jsb; // JSBSim is re-initialised by the next spawn
}

void DriveMode::capture_pose()
{
	if (ac_node == nullptr)
		return;
	const Transform3D xf = ac_node->get_global_transform();
	const geo::Geodetic g = geo::geodetic_of(xf.origin);
	const Vector2 lv = Geo::wgs84_to_lv95(g.lat, g.lon);
	e = lv.x;
	n = lv.y;
	h = g.h;
	heading_deg = geo::true_heading_deg(xf.basis, g.lat, g.lon);
	grid_offset_deg = Geo::lv95_grid_convergence_deg(g.lat, g.lon);
	speed = 0.0;
	steer_deg = 0.0;
	pitch = roll = 0.0;
}

double DriveMode::ground_at(double pe, double pn) const
{
	if (world == nullptr)
		return NAN;
	const Vector3 p = WorldScenery::ac_transform_at(pe, pn, h, heading_deg, Vector3(1, 1, 1)).origin;
	return world->ground_height_below(p);
}

void DriveMode::step(double delta, double throttle, double brake, double steer, bool handbrake)
{
	if (delta <= 0.0)
		return;
	throttle = CLAMP(throttle, 0.0, 1.0);
	brake = CLAMP(brake, 0.0, 1.0);
	steer = CLAMP(steer, -1.0, 1.0);

	// Steering: the lock shrinks with speed so the lateral acceleration
	// v^2 / R = v^2 tan(steer) / L stays under lat_accel_max (no skidding in
	// a kinematic car); the wheel turns at a finite rate toward the target
	// and centres itself when released.
	const double v2 = speed * speed;
	const double lock = v2 > 0.01 ? MIN(max_steer_deg, Math::rad_to_deg(std::atan(lat_accel_max * wheelbase_m / v2))) : max_steer_deg;
	const double target = steer * lock;
	const double max_turn = steer_rate_deg_s * delta;
	steer_deg += CLAMP(target - steer_deg, -max_turn, max_turn);

	// Longitudinal: throttle drives forward, the brake slows the car and,
	// once it stands, backs it up; a coasting car loses speed to rolling
	// resistance and air drag; the handbrake stops it fast.
	double a = 0.0;
	const bool stopped = std::abs(speed) < 0.05;
	// A train's keys end at a stand: slowing down stops it (press again to
	// back up), and the throttle stops a train that is backing up.
	if (brake <= 0.0)
		stand_latch_brake = false;
	if (throttle <= 0.0)
		stand_latch_throttle = false;
	const bool was_forward = speed > 0.05, was_backward = speed < -0.05;
	if (throttle > 0.0 && speed > -0.05 && !stand_latch_throttle)
		a += throttle * accel;
	else if (train && throttle > 0.0 && was_backward)
		a += throttle * brake_decel;
	if (brake > 0.0)
	{
		if (speed > 0.05)
			a -= brake * brake_decel;
		else if (throttle <= 0.0 && !stand_latch_brake)
			a -= brake * accel * 0.6; // reverse
	}
	// A train holds the speed it was given (the driver sets it, the
	// locomotive keeps it): resistance only counts against the throttle,
	// where it sets the top speed.
	const bool hold = train && throttle <= 0.0 && brake <= 0.0;
	if (!stopped && !hold)
	{
		const double s = speed > 0.0 ? 1.0 : -1.0;
		a -= s * (rolling + aero * speed * speed);
	}
	double next = speed + a * delta;
	if (handbrake)
	{
		const double d = brake_decel * 1.5 * delta;
		next = std::abs(next) <= d ? 0.0 : next - (next > 0.0 ? d : -d);
	}
	// resistance never reverses the direction of travel on its own
	if (throttle <= 0.0 && brake <= 0.0 && speed != 0.0 && (next > 0.0) != (speed > 0.0))
		next = 0.0;
	if (train && was_forward && brake > 0.0 && next <= 0.05)
	{
		next = 0.0;
		stand_latch_brake = true;
	}
	if (train && was_backward && throttle > 0.0 && next >= -0.05)
	{
		next = 0.0;
		stand_latch_throttle = true;
	}
	speed = CLAMP(next, -max_reverse, max_speed);
	if (std::abs(speed) < 0.06 && throttle <= 0.0 && brake <= 0.0)
		speed = 0.0; // the same band as "stopped": no resistance below it either

	if (train)
	{
		move_train(delta);
		return;
	}
	// Bicycle model: yaw rate = v / L * tan(steer); then along the heading
	// in the LV95 grid (true heading + grid convergence).
	const double yaw_rate = speed / wheelbase_m * std::tan(Math::deg_to_rad(steer_deg));
	heading_deg = Math::fposmod(heading_deg + Math::rad_to_deg(yaw_rate * delta), 360.0);
	const double gh = Math::deg_to_rad(heading_deg + grid_offset_deg);
	const double ne = e + std::sin(gh) * speed * delta;
	const double nn = n + std::cos(gh) * speed * delta;
	const int wall = blocked_by_tunnel_wall(ne, nn, gh);
	if (wall != 0)
	{
		// One leading corner at the wall: the car scrapes along it, turned
		// away from the wall and slowed; both corners: it stands.
		if (wall == 2)
		{
			speed = 0.0;
		}
		else
		{
			const double dir = speed > 0.0 ? 1.0 : -1.0;
			heading_deg = Math::fposmod(heading_deg + wall * dir * 70.0 * delta, 360.0);   // left corner (+1): turn right
			speed *= MAX(0.0, 1.0 - 3.0 * delta);
		}
		return;
	}
	e = ne;
	n = nn;
}

// Inside a tube the roadway (and its walkways) is all there is to drive on:
// a move that would put a leading corner of the body where there is neither
// tunnel floor nor a road surface (the open road at a portal) is refused.
// Returns 0 = free, +1 = the left leading corner is at the wall, -1 = the
// right one, 2 = both.
int DriveMode::blocked_by_tunnel_wall(double ne, double nn, double gh) const
{
	if (world == nullptr || speed == 0.0)
		return 0;
	const Vector2 here = Geo::lv95_to_wgs84(e, n);
	if (std::isnan(world->tunnel_floor_at(here.x, here.y, h)))
		return 0;
	int hit = 0;
	const double dir = speed > 0.0 ? 1.0 : -1.0;
	const double reach = wheelbase_m * 0.5 + 0.7;         // overhang
	const double half = track_m * 0.5 + 0.2;              // body beside the wheels
	const Vector2 along(std::sin(gh), std::cos(gh));
	const Vector2 left(-std::cos(gh), std::sin(gh));
	for (int side = -1; side <= 1; side += 2)
	{
		const Vector2 c = Vector2(ne, nn) + along * (dir * reach) + left * (side * half);
		const Vector2 ll = Geo::lv95_to_wgs84(c.x, c.y);
		if (std::isnan(world->tunnel_floor_at(ll.x, ll.y, h)) && std::isnan(world->road_surface_at(ll.x, ll.y, h)))
			hit = hit == 0 ? side : 2;
	}
	return hit;
}

void DriveMode::apply_pose()
{
	if (ac_node == nullptr)
		return;
	const double gh = Math::deg_to_rad(heading_deg + grid_offset_deg);
	const Vector2 along(std::sin(gh), std::cos(gh));
	const Vector2 left(-std::cos(gh), std::sin(gh));
	const double hc = ground_at(e, n);
	if (!std::isnan(hc))
	{
		h = hc;
		// pitch / roll from the wheel heights, smoothed (a 2 m posting steps)
		const Vector2 f = Vector2(e, n) + along * (wheelbase_m * 0.5);
		const Vector2 r = Vector2(e, n) - along * (wheelbase_m * 0.5);
		const Vector2 l = Vector2(e, n) + left * (track_m * 0.5);
		const Vector2 rt = Vector2(e, n) - left * (track_m * 0.5);
		const double hf = ground_at(f.x, f.y), hr = ground_at(r.x, r.y);
		const double hl = ground_at(l.x, l.y), hrt = ground_at(rt.x, rt.y);
		const double tp = (std::isnan(hf) || std::isnan(hr)) ? 0.0 : std::atan2(hf - hr, wheelbase_m);
		const double tr = (std::isnan(hl) || std::isnan(hrt)) ? 0.0 : std::atan2(hl - hrt, track_m);
		const double k = 0.25;
		pitch += (tp - pitch) * k;
		roll += (tr - roll) * k;
	}
	Transform3D xf = WorldScenery::ac_transform_at(e, n, h + clearance_m, heading_deg, Vector3(1, 1, 1));
	// AC frame: +Z nose, +X left, +Y up. Nose up = rotate about +X by -pitch,
	// left side up = rotate about +Z by +roll.
	xf.basis = xf.basis * Basis(Vector3(1, 0, 0), -pitch) * Basis(Vector3(0, 0, 1), roll);
	xf.basis = xf.basis * Basis::from_scale(ac_node->get_scale());
	ac_node->set_global_transform(xf);
}

bool DriveMode::engage(Object *p_jsb, int rebase_cooldown)
{
	if (!armed)
		return false;
	JSBGodot *fdm = Object::cast_to<JSBGodot>(p_jsb);
	if (!active)
	{
		if (rebase_cooldown > 0)
			return false; // the spawn still pins the node
		capture_pose();
		if (train && !snap_to_rail())
		{
			UtilityFunctions::push_warning("DriveMode: no rail track graph (rails/tracks.json) here: the train stays where it is");
			armed = false;
			return false;
		}
		active = true;
		UtilityFunctions::print(vformat("=== DRIVE MODE ON === at E=%.0f N=%.0f heading %.0f (%s / %s drive, %s / %s steer, %s handbrake)",
				e, n, heading_deg, KeyBindings::label("drive_accelerate"), KeyBindings::label("drive_brake"),
				KeyBindings::label("drive_left"), KeyBindings::label("drive_right"), KeyBindings::label("drive_handbrake")));
	}
	// JSBSim never moves the node while we drive (the rebase release and a
	// slew exit both clear the flag).
	if (fdm != nullptr && !fdm->is_slew_mode())
		fdm->set_slew_mode(true);
	return true;
}

bool DriveMode::place(Object *p_jsb, int rebase_cooldown)
{
	if (!engage(p_jsb, rebase_cooldown))
		return false;
	if (train)
		apply_pose_train();
	else
		apply_pose();
	return true;
}

bool DriveMode::update(double delta, Object *p_jsb, int rebase_cooldown, double joy_steer, double joy_accelerate, double joy_brake, bool joy_handbrake)
{
	if (!engage(p_jsb, rebase_cooldown))
		return false;
	// keyboard and gamepad together: the larger input wins
	const double throttle = MAX(KeyBindings::pressed("drive_accelerate") ? 1.0 : 0.0, CLAMP(joy_accelerate, 0.0, 1.0));
	const double brake = MAX(KeyBindings::pressed("drive_brake") ? 1.0 : 0.0, CLAMP(joy_brake, 0.0, 1.0));
	const double key_steer = (KeyBindings::pressed("drive_right") ? 1.0 : 0.0) - (KeyBindings::pressed("drive_left") ? 1.0 : 0.0);
	const double steer = std::abs(joy_steer) > std::abs(key_steer) ? CLAMP(joy_steer, -1.0, 1.0) : key_steer;
	step(delta, throttle, brake, train ? 0.0 : steer, KeyBindings::pressed("drive_handbrake") || joy_handbrake);
	if (train)
		apply_pose_train();
	else
		apply_pose();
	hud();
	return true;
}

void DriveMode::hud()
{
	if (speed_label != nullptr)
		speed_label->set_text(vformat("Speed: %.0f km/h%s", std::abs(speed) * 3.6, speed < -0.05 ? " (reverse)" : ""));
	if (altitude_label != nullptr)
		altitude_label->set_text(vformat("Ground: %.1f m ASL", h));
	if (vspeed_label != nullptr)
		vspeed_label->set_text(train ? (route_name.is_empty() ? vformat("Track %d", get_rail_track())
										: ((tr >= 0 && tr < (int)rail_goal.size() && rail_goal[tr]) ? String("Arrived: ") + route_name
												: ((tr >= 0 && (size_t)tr * 2 + tdir < rail_dist.size() && !std::isfinite(rail_dist[(size_t)tr * 2 + tdir]))
																? String("No way to ") + route_name + " from here" : String("To ") + route_name)))
								 : vformat(String::utf8("Steer: %+.0f°"), steer_deg));
	if (throttle_label != nullptr && train)
		throttle_label->set_text(vformat("%s faster, %s slower / reverse (speed holds), %s emergency brake", KeyBindings::label("drive_accelerate"),
				KeyBindings::label("drive_brake"), KeyBindings::label("drive_handbrake")));
	else if (throttle_label != nullptr)
		throttle_label->set_text(vformat("%s / %s drive, %s / %s steer, %s handbrake", KeyBindings::label("drive_accelerate"), KeyBindings::label("drive_brake"),
				KeyBindings::label("drive_left"), KeyBindings::label("drive_right"), KeyBindings::label("drive_handbrake")));
	if (heading_label != nullptr)
		heading_label->set_text(vformat(String::utf8("Heading: %03.0f°"), heading_deg));
	if (heading_deg_label != nullptr)
		heading_deg_label->set_text("=== DRIVING ===");
}

} // namespace jsbgodot
