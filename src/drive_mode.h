#ifndef DRIVE_MODE_H
#define DRIVE_MODE_H

#include <godot_cpp/core/defs.hpp>
#include <godot_cpp/classes/label.hpp>
#include <godot_cpp/classes/node3d.hpp>
#include <godot_cpp/classes/ref_counted.hpp>
#include <godot_cpp/variant/dictionary.hpp>
#include <godot_cpp/variant/packed_int32_array.hpp>
#include <godot_cpp/variant/packed_string_array.hpp>
#include <godot_cpp/variant/packed_vector2_array.hpp>
#include <godot_cpp/variant/transform3d.hpp>
#include <godot_cpp/variant/vector2.hpp>

#include <unordered_map>
#include <vector>

using namespace godot;

namespace jsbgodot
{

    class WorldScenery;

    // Ground vehicles (the welcome screen's "Vehicles" frame): a kinematic
    // car that drives the AC node over the drawn ground, no physics engine.
    // JSBSim stays paused (slew flag) the whole time, exactly as in slew mode,
    // so the aircraft machinery (cameras, HUD labels, map, spawn) keeps working
    // on the same node.
    //
    // Model: a bicycle model on the LV95 plane. State = position (e, n), true
    // heading, speed along the heading, steering angle. Throttle and brake are
    // accelerations, the brake held at standstill reverses, drag and rolling
    // resistance slow a coasting car, the steering lock shrinks with speed and
    // self-centres. Every frame the ground height is sampled under the four
    // wheels (WorldScenery::ground_height_below: terrain plus the drawn
    // runway / taxiway / apron surface), the car sits on the centre height and
    // pitches / rolls with the wheel heights.
    //
    // Flow (node_3d.gd): arm() on Fly! with a vehicle, update() every frame;
    // the drive engages once the spawn's rebase cooldown has released the
    // node, and disengage() on the next Fly! / Edit.
    //
    // Keys (Settings > Keyboard, section Vehicle): drive_accelerate,
    // drive_brake, drive_left, drive_right, drive_handbrake; gamepad (Settings
    // > Joystick): drive_steer, drive_accelerate, drive_brake, drive_handbrake.
    class DriveMode : public RefCounted
    {
        GDCLASS(DriveMode, RefCounted);

    public:
        static void _bind_methods();
        DriveMode();

        // ac_node = the AC root; world = the WorldScenery module (ground
        // heights), may be null (tests: the car then keeps its height). The
        // labels are the HUD readouts the drive overwrites (null = skipped).
        void register_nodes(Node3D *ac_node, Object *world,
                            Label *speed_label, Label *altitude_label, Label *vspeed_label,
                            Label *throttle_label, Label *heading_label, Label *heading_deg_label);
        // Vehicle parameters from the aircraft.cfg [vehicle] section
        // (AircraftRig::get_vehicle_params); missing keys keep the defaults.
        void configure(const Dictionary &params);
        // Fly! with a vehicle: engage at the first update() whose rebase
        // cooldown is 0 (the spawn has placed the node for good).
        void arm(Object *p_jsb);
        // A train (kind "train"): it rides the track graph of the rail bake
        // (rails/tracks.json, scripts/railnet/graph.py). load_rail_graph
        // reads the files (once per set); arm_train engages like arm(), then
        // the train snaps to the track nearest to where the spawn put it and
        // faces the way the node looks. Throttle and brake as for the car;
        // the switches are set towards the bake's goal station when it runs
        // forward and straight on when it backs up.
        bool load_rail_graph(const PackedStringArray &files);
        void arm_train(Object *p_jsb);
        // Set the switches towards a station: the cheapest way from every
        // track to one of `goal_tracks` (ids of tracks.json; trains keep to
        // the left-hand track of a double line). False when the graph has no
        // routing data or no such track; the bake's own setting then stays.
        bool route_to(const PackedInt32Array &goal_tracks, const String &name);
        // The way ahead as LV95 points (for the map), up to the goal.
        PackedVector2Array get_route_points() const;
        String get_route_goal() const { return route_name; }
        // The wagons: the pose of a vehicle whose middle is `behind_m` behind
        // the locomotive's along the way the train came, standing on bogie
        // pivots `bogie_m` apart (node frame as the locomotive: +Z forward,
        // unit scale). set_train_behind: how far the train reaches behind
        // the locomotive's middle (it stops before a track's end backing up).
        Transform3D get_car_transform(double behind_m, double bogie_m) const;
        void set_train_behind(double m) { train_behind_m = MAX(0.0, m); }
        bool is_train() const { return train; }
        int get_rail_track() const { return tr >= 0 && tr < (int)rail.size() ? rail[tr].id : -1; }
        void disengage(Object *p_jsb);
        // Per frame. Returns true while driving (the caller then skips the
        // flight controls and the normal HUD, as for slew mode). The joystick
        // values are the calibrated JoystickConfig axes drive_steer [-1, 1],
        // drive_accelerate / drive_brake [0, 1] and the drive_handbrake button;
        // they combine with the keyboard (the larger input wins).
        // Stand where driving will start, without driving: the vehicle on the
        // ground / on its track as soon as the spawn lets go of the node
        // (while the intro zoom still plays). True once it stands.
        bool place(Object *p_jsb, int rebase_cooldown);
        bool engage(Object *p_jsb, int rebase_cooldown);
        bool update(double delta, Object *p_jsb, int rebase_cooldown,
                    double joy_steer = 0.0, double joy_accelerate = 0.0, double joy_brake = 0.0, bool joy_handbrake = false);
        bool is_active() const { return active; }
        bool is_armed() const { return armed; }

        // One kinematic step with explicit inputs in [0, 1] / [-1, 1] (also
        // the test hook). Moves the state, not the node.
        void step(double delta, double throttle, double brake, double steer, bool handbrake);
        // The node from the state (position, heading, ground heights).
        void apply_pose();
        // Start the state from the node's pose (position, heading; speed 0).
        void capture_pose();

        double get_speed_kmh() const { return speed * 3.6; }
        double get_heading_deg() const { return heading_deg; }
        double get_steer_deg() const { return steer_deg; }
        Vector2 get_lv95() const { return Vector2(e, n); }
        void set_lv95(double p_e, double p_n) { e = p_e; n = p_n; }
        void set_heading_deg(double h) { heading_deg = h; }

    protected:
        // ── parameters (defaults: a small car) ──
        double wheelbase_m = 2.6;
        double track_m = 1.5;
        double max_speed = 140.0 / 3.6;     // m/s forward
        double max_reverse = 15.0 / 3.6;    // m/s
        double accel = 3.5;                 // m/s^2 full throttle
        double brake_decel = 8.0;           // m/s^2 full brake
        double max_steer_deg = 32.0;        // lock at standstill
        double steer_rate_deg_s = 120.0;    // toward the target
        double clearance_m = 0.0;           // node origin above the ground
        double rolling = 0.4;               // m/s^2
        double aero = 0.0045;               // m/s^2 per (m/s)^2 (set from accel / max_speed in configure)
        double lat_accel_max = 6.0;         // m/s^2: the steering lock at speed

        // ── state ──
        bool armed = false;
        bool active = false;
        double e = 0.0, n = 0.0;            // LV95
        double heading_deg = 0.0;           // true
        double grid_offset_deg = 0.0;       // grid = true + offset (LV95 convergence)
        double h = 0.0;                     // last height ASL of the node origin
        double speed = 0.0;                 // m/s, + forward
        double steer_deg = 0.0;             // + right
        double pitch = 0.0, roll = 0.0;     // rad, smoothed

        Node3D *ac_node = nullptr;
        WorldScenery *world = nullptr;
        Label *speed_label = nullptr;
        Label *altitude_label = nullptr;
        Label *vspeed_label = nullptr;
        Label *throttle_label = nullptr;
        Label *heading_label = nullptr;
        Label *heading_deg_label = nullptr;

        // ── train ──
        struct RailTrack
        {
            int id = 0;
            std::vector<double> e, n, z, cum;
        };
        static constexpr double RAIL_TOP_DRAWN_M = 0.372; // rail top over the bake's sleeper top: 0.2 m tile lift + 0.172 m rail
        std::vector<RailTrack> rail;
        std::unordered_map<int64_t, int64_t> rail_next, rail_straight; // (track index * 2 + dir) -> the same
        String rail_key;
        std::unordered_map<int, int> rail_index;        // track id -> index
        std::vector<std::vector<int64_t>> rail_succ;    // per state: what can follow, the straightest first
        std::vector<double> rail_cost, rail_dist;       // per state
        std::vector<char> rail_goal;                    // per track
        String route_name;
        double length_m = 15.0;                         // over the buffers
        bool train = false;
        // a train keeps its speed with no key pressed; a key that brought it to a stand does nothing more until released
        bool stand_latch_brake = false, stand_latch_throttle = false;
        int tr = -1;          // track index
        double ts = 0.0;      // metres along it
        int tdir = 0;         // 0: the train looks towards the track's end, 1: towards its start
        bool rail_advance(int &t, double &s, int &d, double ds, bool goal, std::vector<int64_t> *entered = nullptr) const;
        // The way the train came: the (track, direction) states it ran
        // through, the last one the locomotive's. Wagons follow it, and so
        // does the train when it backs up.
        std::vector<int64_t> trail;
        double train_behind_m = 0.0;
        bool rail_behind(double dist, int &t, double &s, int &d, int *trail_idx = nullptr) const;
        void rail_point(int t, double s, double &pe, double &pn, double &pz) const;
        bool snap_to_rail();
        void move_train(double delta);
        void apply_pose_train();

        double ground_at(double pe, double pn) const;

        int blocked_by_tunnel_wall(double ne, double nn, double gh) const;
        void hud();
    };

} // namespace jsbgodot

#endif
