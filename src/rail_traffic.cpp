#include "rail_traffic.h"

#include <godot_cpp/classes/file_access.hpp>
#include <godot_cpp/classes/geometry_instance3d.hpp>
#include <godot_cpp/classes/gltf_document.hpp>
#include <godot_cpp/classes/gltf_state.hpp>
#include <godot_cpp/classes/json.hpp>
#include <godot_cpp/classes/mesh_instance3d.hpp>
#include <godot_cpp/classes/time.hpp>
#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/core/math.hpp>
#include <godot_cpp/core/memory.hpp>
#include <godot_cpp/variant/utility_functions.hpp>

#include <algorithm>
#include <cmath>
#include <functional>

#include "aircraft_config.h"
#include "aircraft_model_loader.h"
#include "geo.h"
#include "geo_frame.h"
#include "world_scenery.h"

using namespace godot;

namespace jsbgodot
{

void RailTraffic::_bind_methods()
{
	ClassDB::bind_method(D_METHOD("load", "tracks_file", "timetable_file"), &RailTraffic::load);
	ClassDB::bind_method(D_METHOD("set_train", "aircraft_id", "ac_scale"), &RailTraffic::set_train);
	ClassDB::bind_method(D_METHOD("set_train_for_kind", "kind", "aircraft_id", "ac_scale"), &RailTraffic::set_train_for_kind);
	ClassDB::bind_method(D_METHOD("set_train_for_operator", "operator_prefix", "aircraft_id", "ac_scale"), &RailTraffic::set_train_for_operator);
	ClassDB::bind_method(D_METHOD("set_clock", "use_system_time", "time_of_day_min"), &RailTraffic::set_clock);
	ClassDB::bind_method(D_METHOD("set_clock_override", "day", "seconds"), &RailTraffic::set_clock_override);
	ClassDB::bind_method(D_METHOD("set_enabled", "on"), &RailTraffic::set_enabled);
	ClassDB::bind_method(D_METHOD("update", "delta", "camera_ecef"), &RailTraffic::update);
	ClassDB::bind_method(D_METHOD("get_run_count"), &RailTraffic::get_run_count);
	ClassDB::bind_method(D_METHOD("get_active_count"), &RailTraffic::get_active_count);
	ClassDB::bind_method(D_METHOD("get_drawn_trains"), &RailTraffic::get_drawn_trains);
	ClassDB::bind_method(D_METHOD("get_drawn_vehicles"), &RailTraffic::get_drawn_vehicles);
	ClassDB::bind_method(D_METHOD("get_positions"), &RailTraffic::get_positions);
	ClassDB::bind_method(D_METHOD("get_ids"), &RailTraffic::get_ids);
	ClassDB::bind_method(D_METHOD("get_clock_seconds"), &RailTraffic::get_clock_seconds);
	ClassDB::bind_method(D_METHOD("get_clock_day"), &RailTraffic::get_clock_day);
}

// Swiss local time as seconds since 1970 (CET, or CEST from the last Sunday
// of March to the last Sunday of October, 01:00 UTC): the timetable's clock,
// whatever zone the computer is set to.
static double swiss_now()
{
	const double utc = Time::get_singleton()->get_unix_time_from_system();
	const Dictionary d = Time::get_singleton()->get_datetime_dict_from_unix_time((int64_t)utc);
	const int year = d["year"];
	auto last_sunday = [year](int month) {
		const int64_t t = Time::get_singleton()->get_unix_time_from_datetime_string(vformat("%04d-%02d-31T01:00:00", year, month));
		const int weekday = (int)(((t / 86400) + 4) % 7); // 0 = Sunday
		return t - (int64_t)weekday * 86400;
	};
	const bool summer = utc >= (double)last_sunday(3) && utc < (double)last_sunday(10);
	return utc + (summer ? 7200.0 : 3600.0);
}

bool RailTraffic::load(const String &tracks_file, const String &timetable_file)
{
	const String key = tracks_file + String("|") + timetable_file;
	if (key == loaded_key)
		return !runs.empty();
	loaded_key = key;
	tracks.clear();
	operators.clear();
	operator_fleet.clear();
	paths.clear();
	runs.clear();
	services.clear();
	today.clear();
	active_pos.clear();
	listed_day = -2;
	if (!FileAccess::file_exists(tracks_file) || !FileAccess::file_exists(timetable_file))
		return false;
	const Variant tv = JSON::parse_string(FileAccess::get_file_as_string(tracks_file));
	const Variant sv = JSON::parse_string(FileAccess::get_file_as_string(timetable_file));
	if (tv.get_type() != Variant::DICTIONARY || sv.get_type() != Variant::DICTIONARY)
		return false;
	std::unordered_map<int, int> index;
	const Dictionary tdict = Dictionary(tv).get("tracks", Dictionary());
	const Array ids = tdict.keys();
	for (int i = 0; i < ids.size(); i++)
	{
		const Array pts = Dictionary(tdict[ids[i]]).get("pts", Array());
		Track t;
		for (int k = 0; k < pts.size(); k++)
		{
			const Array p = pts[k];
			if (p.size() < 3)
				continue;
			t.e.push_back(p[0]);
			t.n.push_back(p[1]);
			t.z.push_back(p[2]);
		}
		if (t.e.size() < 2)
			continue;
		index[(int)String(ids[i]).to_int()] = (int)tracks.size();
		tracks.push_back(std::move(t));
	}
	const Dictionary doc = sv;
	const int64_t first = Time::get_singleton()->get_unix_time_from_datetime_string(String(doc.get("day0", "1970-01-01")));
	day0 = first / 86400;
	days = (int)doc.get("days", 0);
	const Array sarr = doc.get("services", Array());
	for (int i = 0; i < sarr.size(); i++)
	{
		const PackedByteArray b = String(sarr[i]).hex_decode();
		services.emplace_back(b.ptr(), b.ptr() + b.size());
	}
	const Array parr = doc.get("paths", Array());
	std::vector<char> path_ok(parr.size(), 1);
	for (int i = 0; i < parr.size(); i++)
	{
		const Dictionary pd = parr[i];
		Path p;
		p.a = pd.get("a", 0.0);
		p.b = pd.get("b", 0.0);
		const Array st = pd.get("st", Array());
		for (int k = 0; k < st.size(); k++)
		{
			const Array s = st[k];
			const auto it = index.find((int)s[0]);
			if (it == index.end())
			{
				path_ok[i] = 0;
				break;
			}
			p.states.push_back(it->second * 2 + (int)s[1]);
		}
		paths.push_back(std::move(p));
	}
	const Array rarr = doc.get("runs", Array());
	for (int i = 0; i < rarr.size(); i++)
	{
		const Dictionary rd = rarr[i];
		Run r;
		r.service = rd.get("s", 0);
		r.kind = rd.get("k", 0);
		r.op = rd.get("o", -1);
		r.t0 = rd.get("t0", 0);
		r.t1 = rd.get("t1", 0);
		const Array legs = rd.get("l", Array());
		bool ok = r.service >= 0 && r.service < (int)services.size();
		for (int k = 0; k < legs.size() && ok; k++)
		{
			const Array l = legs[k];
			const Leg leg{(int)l[0], (int)l[1], (int)l[2]};
			ok = leg.path >= 0 && leg.path < (int)paths.size() && path_ok[leg.path] && leg.arr > leg.dep;
			r.legs.push_back(leg);
		}
		if (ok && !r.legs.empty())
			runs.push_back(std::move(r));
	}
	operators.clear();
	const Array oarr = doc.get("operators", Array());
	for (int i = 0; i < oarr.size(); i++)
		operators.push_back(String(oarr[i]));
	match_operators();
	UtilityFunctions::print(vformat("RailTraffic: %d trains in the timetable (%s), %d paths over %d tracks", (int64_t)runs.size(),
									String(doc.get("feed", "")), (int64_t)paths.size(), (int64_t)tracks.size()));
	return !runs.empty();
}

void RailTraffic::clear_parts(std::vector<Part> &parts)
{
	for (Part &p : parts)
		if (p.node != nullptr)
			p.node->queue_free();
	parts.clear();
}

// Every mesh of a model as one MultiMesh: an instance per vehicle.
void RailTraffic::add_parts(const String &glb, const Transform3D &xf, int capacity, std::vector<Part> &out, const String &name)
{
	clear_parts(out);
	if (glb.is_empty() || !FileAccess::file_exists(glb))
	{
		UtilityFunctions::push_warning("RailTraffic: model not found: ", glb);
		return;
	}
	Ref<GLTFDocument> doc;
	doc.instantiate();
	Ref<GLTFState> state;
	state.instantiate();
	if (doc->append_from_file(glb, state) != OK)
		return;
	Node *root = doc->generate_scene(state);
	if (root == nullptr)
		return;
	std::function<void(Node *, const Transform3D &)> walk = [&](Node *n, const Transform3D &parent) {
		Transform3D here = parent;
		if (Node3D *n3 = Object::cast_to<Node3D>(n))
			here = parent * n3->get_transform();
		if (MeshInstance3D *mi = Object::cast_to<MeshInstance3D>(n))
		{
			if (mi->get_mesh().is_valid())
			{
				Part p;
				p.local = here;
				p.mm.instantiate();
				p.mm->set_transform_format(MultiMesh::TRANSFORM_3D);
				p.mm->set_mesh(mi->get_mesh());
				p.mm->set_instance_count(capacity);
				p.mm->set_visible_instance_count(0);
				p.node = memnew(MultiMeshInstance3D);
				p.node->set_name(vformat("%s_%d", name, (int64_t)out.size()));
				p.node->set_multimesh(p.mm);
				p.node->set_cast_shadows_setting(GeometryInstance3D::SHADOW_CASTING_SETTING_OFF);
				// the instances move every frame: one box for all, no culling of the batch
				p.node->set_custom_aabb(AABB(Vector3(-1, -1, -1) * (COACH_RANGE_M + REANCHOR_M) * 1.2, Vector3(2, 2, 2) * (COACH_RANGE_M + REANCHOR_M) * 1.2));
				add_child(p.node);
				out.push_back(p);
			}
		}
		for (int i = 0; i < n->get_child_count(); i++)
			walk(n->get_child(i), here);
	};
	walk(root, xf);
	memdelete(root);
}

void RailTraffic::load_fleet(Fleet &f, const String &aircraft_id, double ac_scale)
{
	const Ref<AircraftConfig> cfg = AircraftConfig::load_for_aircraft(aircraft_id);
	if (cfg.is_null() || !cfg->is_loaded())
	{
		UtilityFunctions::push_warning("RailTraffic: no vehicle definition for ", aircraft_id);
		return;
	}
	f.loco_len = cfg->get_float("vehicle", "length_m", 15.4);
	f.loco_bogie = cfg->get_float("vehicle", "wheelbase_m", 10.0);
	f.coach_len = cfg->get_float("train", "wagon_length_m", 26.4);
	f.coach_bogie = cfg->get_float("train", "wagon_bogie_m", 19.0);
	f.loco_range = MIN(cfg->get_float("train", "traffic_loco_range_m", LOCO_RANGE_M), COACH_RANGE_M);
	f.loco_max = f.loco_range > LOCO_RANGE_M ? COACH_MAX / 3 : LOCO_MAX;
	f.units = MAX(1, cfg->get_int("train", "traffic_units", 1));
	const Transform3D under_ac = Transform3D(Basis::from_scale(Vector3(ac_scale, ac_scale, ac_scale)), Vector3()) * AircraftModelLoader::model_transform(cfg);
	add_parts(AircraftConfig::resolve_aircraft_file(aircraft_id, cfg->get_string("model", "file", "")), under_ac, f.loco_max, f.loco_parts, aircraft_id + String("_Loco"));
	for (std::vector<Part> &parts : f.coach_parts)
		clear_parts(parts);
	f.coach_parts.clear();
	const PackedStringArray models = cfg->get_string("train", "wagon_model", "").split(",", false);
	for (int i = 0; i < models.size(); i++)
	{
		f.coach_parts.emplace_back();
		add_parts(AircraftConfig::resolve_aircraft_file(aircraft_id, models[i].strip_edges()), Transform3D(), COACH_MAX, f.coach_parts.back(),
				  aircraft_id + vformat("_Coach%d", i));
	}
	f.coach_xf.assign(f.coach_parts.size(), std::vector<Transform3D>());
	UtilityFunctions::print(vformat("RailTraffic: vehicles from %s (%d locomotive meshes, %d coach models)", aircraft_id, (int64_t)f.loco_parts.size(),
									(int64_t)f.coach_parts.size()));
}

void RailTraffic::set_train(const String &aircraft_id, double ac_scale)
{
	if (fleets.empty())
		fleets.emplace_back();
	load_fleet(fleets[0], aircraft_id, ac_scale);
}

void RailTraffic::set_train_for_kind(int kind, const String &aircraft_id, double ac_scale)
{
	if (fleets.empty())
		fleets.emplace_back();
	const auto it = kind_fleet.find(kind);
	if (it == kind_fleet.end())
	{
		kind_fleet[kind] = (int)fleets.size();
		fleets.emplace_back();
		load_fleet(fleets.back(), aircraft_id, ac_scale);
	}
	else
		load_fleet(fleets[it->second], aircraft_id, ac_scale);
}

void RailTraffic::set_train_for_operator(const String &operator_prefix, const String &aircraft_id, double ac_scale)
{
	if (fleets.empty())
		fleets.emplace_back();
	for (const std::pair<String, int> &rule : operator_rules)
		if (rule.first == operator_prefix)
		{
			load_fleet(fleets[rule.second], aircraft_id, ac_scale);
			return;
		}
	operator_rules.emplace_back(operator_prefix, (int)fleets.size());
	fleets.emplace_back();
	load_fleet(fleets.back(), aircraft_id, ac_scale);
	match_operators();
}

void RailTraffic::match_operators()
{
	operator_fleet.assign(operators.size(), -1);
	for (size_t i = 0; i < operators.size(); i++)
		for (const std::pair<String, int> &rule : operator_rules)
			if (operators[i].begins_with(rule.first))
			{
				operator_fleet[i] = rule.second;
				break;
			}
}

void RailTraffic::set_clock(bool use_system_time, int time_of_day_min)
{
	if (!use_system_time && (use_system || time_of_day_min != manual_min))
		manual_s = (double)time_of_day_min * 60.0; // a new setting: the clock runs on from it
	use_system = use_system_time;
	manual_min = time_of_day_min;
}

void RailTraffic::set_clock_override(int day, double seconds)
{
	override_day = day;
	override_s = seconds;
}

void RailTraffic::set_enabled(bool on)
{
	enabled = on;
	set_visible(on);
}

bool RailTraffic::service_runs(int service, int day) const
{
	if (day < 0)
		return false;
	const std::vector<uint8_t> &b = services[service];
	return (size_t)(day / 8) < b.size() && ((b[day / 8] >> (7 - day % 8)) & 1);
}

// The runs that can be on their way on this day: the day's own, and those of
// the day before that run past midnight (the timetable counts them 24:00 on).
void RailTraffic::list_day(int day)
{
	today.clear();
	for (int i = 0; i < (int)runs.size(); i++)
	{
		if (service_runs(runs[i].service, day))
			today.emplace_back(i, 0);
		if (runs[i].t1 > 86400 && service_runs(runs[i].service, day - 1))
			today.emplace_back(i, 86400);
	}
	listed_day = day;
}

void RailTraffic::build_path(Path &p) const
{
	p.built = true;
	for (const int st : p.states)
	{
		const Track &t = tracks[st / 2];
		const int n = (int)t.e.size();
		for (int k = 0; k < n; k++)
		{
			const int i = (st & 1) ? n - 1 - k : k;
			if (!p.e.empty() && k == 0)
				continue; // the node shared with the track before
			p.cum.push_back(p.e.empty() ? 0.0 : p.cum.back() + std::hypot(t.e[i] - p.e.back(), t.n[i] - p.n.back()));
			p.e.push_back(t.e[i]);
			p.n.push_back(t.n[i]);
			p.z.push_back(t.z[i]);
		}
	}
}

// Where a run is at time t: the path and the metres along it. A leg is run
// the way a train does: up to speed, cruise, brake, in the time the timetable
// gives it; before a departure the train stands at the platform.
bool RailTraffic::place(const Run &r, double t, int &path, double &x) const
{
	static constexpr double ACC = 0.7, DEC = 0.8; // m/s^2
	if (t < r.t0 || t >= r.t1)
		return false;
	for (size_t i = 0; i < r.legs.size(); i++)
	{
		const Leg &l = r.legs[i];
		const Path &p = paths[l.path];
		if (t <= l.dep)
		{
			path = l.path;
			x = p.a;
			return true;
		}
		if (t < l.arr)
		{
			const double D = p.b - p.a, T = l.arr - l.dep, tau = t - l.dep;
			const double k = 1.0 / ACC + 1.0 / DEC;
			const double disc = T * T - 2.0 * k * D;
			double s;
			if (disc < 0.0)
			{
				const double u = tau / T; // too little time to brake gently: an even ease
				s = D * u * u * (3.0 - 2.0 * u);
			}
			else
			{
				const double v = (T - std::sqrt(disc)) / k;
				const double ta = v / ACC, tb = v / DEC;
				if (tau < ta)
					s = 0.5 * ACC * tau * tau;
				else if (tau < T - tb)
					s = 0.5 * v * ta + v * (tau - ta);
				else
					s = D - 0.5 * DEC * (T - tau) * (T - tau);
			}
			path = l.path;
			x = p.a + s;
			return true;
		}
		if (i + 1 == r.legs.size() || t < r.legs[i + 1].dep)
		{
			path = l.path;
			x = p.b;
			return true;
		}
	}
	return false;
}

void RailTraffic::point(const Path &p, double x, double &pe, double &pn, double &pz)
{
	x = CLAMP(x, 0.0, p.cum.back());
	size_t i = std::upper_bound(p.cum.begin(), p.cum.end(), x) - p.cum.begin();
	i = MIN(MAX(i, (size_t)1), p.cum.size() - 1);
	const double span = p.cum[i] - p.cum[i - 1];
	const double f = span > 1e-9 ? (x - p.cum[i - 1]) / span : 0.0;
	pe = p.e[i - 1] + (p.e[i] - p.e[i - 1]) * f;
	pn = p.n[i - 1] + (p.n[i] - p.n[i - 1]) * f;
	pz = p.z[i - 1] + (p.z[i] - p.z[i - 1]) * f;
}

// A vehicle on two bogie pivots (node frame as the aircraft node: +Z forward).
Transform3D RailTraffic::vehicle(const Path &p, double centre, double bogie, double convergence_deg, bool turned) const
{
	double fe, fn, fz, be, bn, bz;
	point(p, centre + bogie * 0.5, fe, fn, fz);
	point(p, centre - bogie * 0.5, be, bn, bz);
	const double run = std::hypot(fe - be, fn - bn);
	double hd = 0.0, pt = 0.0;
	if (run > 0.5)
	{
		hd = Math::fposmod(Math::rad_to_deg(std::atan2(fe - be, fn - bn)) - convergence_deg, 360.0);
		pt = std::atan2(fz - bz, run);
	}
	Transform3D xf = WorldScenery::ac_transform_at((fe + be) * 0.5, (fn + bn) * 0.5, (fz + bz) * 0.5 + RAIL_TOP_DRAWN_M, hd, Vector3(1, 1, 1));
	xf.basis = xf.basis * Basis(Vector3(1, 0, 0), -pt);
	if (turned)
		xf.basis = xf.basis * Basis(Vector3(0, 1, 0), Math::PI);
	xf.origin -= anchor;
	return xf;
}

void RailTraffic::flush(std::vector<Part> &parts, const std::vector<Transform3D> &xf)
{
	for (Part &p : parts)
	{
		for (size_t i = 0; i < xf.size(); i++)
			p.mm->set_instance_transform((int)i, xf[i] * p.local);
		p.mm->set_visible_instance_count((int)xf.size());
	}
}

void RailTraffic::update(double delta, const Vector3 &camera_ecef)
{
	active_pos.clear();
	active_ids.clear();
	drawn_trains = 0;
	for (Fleet &f : fleets)
	{
		f.loco_xf.clear();
		for (std::vector<Transform3D> &v : f.coach_xf)
			v.clear();
	}
	auto draw = [this]() {
		drawn_locos = drawn_coaches = 0;
		for (Fleet &f : fleets)
		{
			flush(f.loco_parts, f.loco_xf);
			drawn_locos += (int)f.loco_xf.size();
			for (size_t m = 0; m < f.coach_parts.size(); m++)
			{
				flush(f.coach_parts[m], f.coach_xf[m]);
				drawn_coaches += (int)f.coach_xf[m].size();
			}
		}
	};
	if (!enabled || runs.empty() || days <= 0 || fleets.empty())
	{
		draw();
		return;
	}
	// the clock
	int day;
	if (override_day >= 0)
	{
		day = override_day;
		clock_s = override_s;
	}
	else
	{
		const double now = swiss_now();
		day = (int)((int64_t)std::floor(now / 86400.0) - day0);
		if (use_system)
			clock_s = std::fmod(now, 86400.0);
		else
		{
			manual_s = std::fmod(manual_s + delta, 86400.0);
			clock_s = manual_s;
		}
		// outside the timetable's year: the same weekday inside it
		while (day >= days)
			day -= 7;
		while (day < 0)
			day += 7;
	}
	clock_day = day;
	if (day != listed_day)
		list_day(day);

	if (!anchored || anchor.distance_to(camera_ecef) > REANCHOR_M)
	{
		anchor = camera_ecef;
		anchored = true;
		set_global_transform(Transform3D(Basis(), anchor));
	}
	const geo::Geodetic g = geo::geodetic_of(camera_ecef);
	const Vector2 cam = Geo::wgs84_to_lv95(g.lat, g.lon);
	for (const std::pair<int, int> &entry : today)
	{
		const Run &r = runs[entry.first];
		int pi;
		double x;
		if (!place(r, clock_s + entry.second, pi, x))
			continue;
		Path &p = paths[pi];
		if (!p.built)
			build_path(p);
		if (p.cum.size() < 2)
			continue;
		double ce, cn, cz;
		point(p, x, ce, cn, cz);
		active_pos.push_back(Vector2(ce, cn));
		active_ids.push_back(entry.first);
		const double d = std::hypot(ce - cam.x, cn - cam.y);
		if (d > COACH_RANGE_M)
			continue;
		int fi = (r.op >= 0 && r.op < (int)operator_fleet.size()) ? operator_fleet[r.op] : -1;
		if (fi < 0)
		{
			const auto kf = kind_fleet.find(r.kind);
			fi = kf != kind_fleet.end() ? kf->second : 0;
		}
		Fleet &f = fleets[fi];
		const int models = (int)f.coach_parts.size();
		const Vector2 ll = Geo::lv95_to_wgs84(ce, cn);
		const double conv = Geo::lv95_grid_convergence_deg(ll.x, ll.y);
		if (models == 0)
		{
			// railcars: the units coupled, each with its own cabs
			if (f.loco_parts.empty() || (int)f.loco_xf.size() + f.units > f.loco_max)
				continue;
			drawn_trains++;
			const double head = x + f.units * f.loco_len * 0.5;
			for (int u = 0; u < f.units; u++)
				f.loco_xf.push_back(vehicle(p, head - (u + 0.5) * f.loco_len, f.loco_bogie, conv, (u & 1) != 0));
			continue;
		}
		// a fixed unit has one coach of each model; else long-distance trains are longer than the others
		const bool unit = models > 1;
		const int coaches = unit ? models : ((r.kind == 102 || r.kind == 103 || r.kind == 101) ? 7 : 4);
		bool room = true;
		for (int c = 0; c < coaches && room; c++)
			room = (int)f.coach_xf[c % models].size() + (coaches + models - 1) / models <= COACH_MAX;
		if (!room)
			continue;
		const double total = f.loco_len + coaches * f.coach_len;
		const double head = x + total * 0.5;
		// push-pull: on every second run the unit runs with the control car ahead
		const bool turned = unit && (entry.first & 1);
		auto at = [&](double behind_head) { return turned ? head - total + behind_head : head - behind_head; };
		drawn_trains++;
		if (d < f.loco_range && (int)f.loco_xf.size() < f.loco_max && !f.loco_parts.empty())
			f.loco_xf.push_back(vehicle(p, at(f.loco_len * 0.5), f.loco_bogie, conv, turned));
		for (int c = 0; c < coaches; c++)
			f.coach_xf[c % models].push_back(vehicle(p, at(f.loco_len + (c + 0.5) * f.coach_len), f.coach_bogie, conv, turned));
	}
	draw();
}

PackedInt32Array RailTraffic::get_ids() const
{
	PackedInt32Array out;
	for (const int v : active_ids)
		out.push_back(v);
	return out;
}

PackedVector2Array RailTraffic::get_positions() const
{
	PackedVector2Array out;
	for (const Vector2 &v : active_pos)
		out.push_back(v);
	return out;
}

} // namespace jsbgodot
