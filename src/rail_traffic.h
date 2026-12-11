#ifndef RAIL_TRAFFIC_H
#define RAIL_TRAFFIC_H

#include <godot_cpp/classes/multi_mesh.hpp>
#include <godot_cpp/classes/multi_mesh_instance3d.hpp>
#include <godot_cpp/classes/node3d.hpp>
#include <godot_cpp/variant/packed_int32_array.hpp>
#include <godot_cpp/variant/packed_vector2_array.hpp>
#include <godot_cpp/variant/string.hpp>
#include <godot_cpp/variant/transform3d.hpp>

#include <unordered_map>
#include <vector>

using namespace godot;

namespace jsbgodot
{

    // The scheduled trains of the baked railway: every train of the timetable
    // (rails/timetable.json, scripts/railnet/timetable.py, from a GTFS feed)
    // runs by the clock over the track graph of the rail bake
    // (rails/tracks.json), whatever the user flies or drives.
    //
    // A train is not a node. Its place follows from the time alone: the leg
    // of its run the clock is in, and how far along the leg's path a train is
    // that accelerates, cruises and brakes to arrive on time. Per frame that
    // is a few comparisons per train of the day; only the trains near the
    // camera get vehicle poses, and all vehicles of a kind are drawn by one
    // MultiMesh per mesh of the model (no shadows).
    //
    // The clock is Swiss local time: the system's with "use system time",
    // else the time of day of the settings, running on from there.
    class RailTraffic : public Node3D
    {
        GDCLASS(RailTraffic, Node3D);

    public:
        static void _bind_methods();

        // The files of one rail bake. False (and no trains) without them.
        bool load(const String &tracks_file, const String &timetable_file);
        // The vehicles: the locomotive from an aircraft folder's [model]
        // (drawn as under the AC node of scale `ac_scale`) and the coach of
        // its [train] section.
        void set_train(const String &aircraft_id, double ac_scale);
        // Another train for the runs of one kind (the GTFS route type, e.g.
        // 109 = S-Bahn). With several models in its [train] wagon_model the
        // train is a fixed unit: one coach of each, in that order, the last
        // one's far end leading on every second run (push-pull).
        void set_train_for_kind(int kind, const String &aircraft_id, double ac_scale);
        // ... and for the runs of a railway company (the timetable's operator
        // name begins with `operator_prefix`, e.g. "DB Regio"); it wins over
        // the kind. A train without coaches is a railcar: [train]
        // traffic_units of them coupled.
        void set_train_for_operator(const String &operator_prefix, const String &aircraft_id, double ac_scale);
        void set_clock(bool use_system_time, int time_of_day_min);
        // A fixed clock for tests: the day (0 = the timetable's first) and
        // the seconds of it; a negative day returns to set_clock's.
        void set_clock_override(int day, double seconds);
        void set_enabled(bool on);
        void update(double delta, const Vector3 &camera_ecef);

        int get_run_count() const { return (int)runs.size(); }
        int get_active_count() const { return (int)active_pos.size(); }
        int get_drawn_trains() const { return drawn_trains; }
        int get_drawn_vehicles() const { return drawn_coaches + drawn_locos; }
        // LV95 of every train that is on its way or at a platform now.
        PackedVector2Array get_positions() const;
        // The same trains' numbers in the timetable (one train keeps its number).
        PackedInt32Array get_ids() const;
        double get_clock_seconds() const { return clock_s; }
        int get_clock_day() const { return clock_day; }

    protected:
        struct Track { std::vector<double> e, n, z; };
        struct Path
        {
            std::vector<int> states; // track index * 2 + direction
            double a = 0.0, b = 0.0; // metres along it of the two stops
            bool built = false;
            std::vector<double> e, n, z, cum;
        };
        struct Leg { int dep, arr, path; };
        struct Run
        {
            int service = 0, kind = 0, op = -1, t0 = 0, t1 = 0;
            std::vector<Leg> legs;
        };
        struct Part
        {
            Ref<MultiMesh> mm;
            Transform3D local;
            MultiMeshInstance3D *node = nullptr;
        };

        static constexpr double RAIL_TOP_DRAWN_M = 0.372; // as DriveMode: 0.2 m tile lift + 0.172 m rail
        static constexpr double COACH_RANGE_M = 6000.0;   // trains are drawn within this of the camera
        static constexpr double LOCO_RANGE_M = 1500.0;    // a detailed locomotive only this near ([train] traffic_loco_range_m)
        static constexpr double REANCHOR_M = 1500.0;
        static constexpr int COACH_MAX = 768, LOCO_MAX = 48;

        std::vector<Track> tracks;
        std::vector<Path> paths;
        std::vector<Run> runs;
        std::vector<std::vector<uint8_t>> services;
        int64_t day0 = 0; // days since 1970 of the timetable's first day
        int days = 0;
        String loaded_key;

        bool enabled = true;
        bool use_system = true;
        int manual_min = -1;
        double manual_s = 0.0;
        int override_day = -1;
        double override_s = 0.0;
        double clock_s = 0.0;
        int clock_day = -1;
        int listed_day = -2;
        std::vector<std::pair<int, int>> today; // (run, seconds to add to the clock: 0 or 86400)

        std::vector<Vector2> active_pos;
        std::vector<int> active_ids;
        int drawn_trains = 0, drawn_coaches = 0, drawn_locos = 0;

        // The vehicles of one kind of train.
        struct Fleet
        {
            std::vector<Part> loco_parts;
            std::vector<std::vector<Part>> coach_parts; // per coach model
            double loco_len = 15.4, loco_bogie = 10.0, coach_len = 26.4, coach_bogie = 19.0;
            double loco_range = LOCO_RANGE_M;
            int loco_max = LOCO_MAX;
            int units = 1; // railcars coupled when there are no coaches
            std::vector<Transform3D> loco_xf;
            std::vector<std::vector<Transform3D>> coach_xf;
        };
        std::vector<Fleet> fleets;            // 0 = the default train
        std::unordered_map<int, int> kind_fleet; // run kind -> fleet
        std::vector<String> operators;                    // of the timetable
        std::vector<std::pair<String, int>> operator_rules; // name prefix -> fleet
        std::vector<int> operator_fleet;                  // per operator: fleet or -1
        void match_operators();
        Vector3 anchor;
        bool anchored = false;

        bool service_runs(int service, int day) const;
        void list_day(int day);
        void build_path(Path &p) const;
        bool place(const Run &r, double t, int &path, double &x) const;
        static void point(const Path &p, double x, double &pe, double &pn, double &pz);
        Transform3D vehicle(const Path &p, double centre, double bogie, double convergence_deg, bool turned = false) const;
        void load_fleet(Fleet &f, const String &aircraft_id, double ac_scale);
        void add_parts(const String &glb, const Transform3D &xf, int capacity, std::vector<Part> &out, const String &name);
        void clear_parts(std::vector<Part> &parts);
        void flush(std::vector<Part> &parts, const std::vector<Transform3D> &xf);
    };

} // namespace jsbgodot

#endif
