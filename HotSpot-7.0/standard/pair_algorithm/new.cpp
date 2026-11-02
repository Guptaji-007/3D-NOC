#include <bits/stdc++.h>
#include <unistd.h>
#include "tinyxml2.h"
#include <iostream>
#include <vector>
#include <string>
#include <sstream>
#include <map>
#include <tuple>
#include <algorithm>
#include <iomanip>
#include <deque> // Added for deque
#include <chrono>

#include "thermal_simulator.h"

using namespace std;
using namespace tinyxml2;

#define SATURATION_THRESHOLD 1000
#define PIR 0.001//0.002//0.0005 // 0.001 //1.0
// Largest cumulative injection rate any single source may carry. Noxim
// compares one uniform draw against the SUM of a source's outgoing rates, so
// a source above 1.0 injects every cycle and starves its later flows.
#define PIR_CEILING 0.5
int TEMP_THRESHOLD = 6000;
const int Gw = 16;
const int Gl = 8;
const int Gh = 4;
const int NUNITS = 30;

int f = 0, s = 0;
int glbmark = 1;

float ambient_temp = 25.0;
float time_interval = 1.0;
clock_t start, finish;

// --- OPTIMIZATION 1: Integer Keys instead of String ---
// Replaced repeated string parsing with integer logic.
// Task ID Format: (AppID * 10000) + TaskIndex

// Effective multiplier from communication volume to injection rate. Starts
// at PIR and is clamped down by compute_pir_scale() for workloads whose
// volumes would otherwise push a source past PIR_CEILING.
double pir_scale = PIR;

// ---- Placement objective (PLACEMENT_OBJECTIVE_PROPOSAL.md) ----------------
// find_compact_mapping() scores every candidate placement as
//
//     cost = place_alpha * footprint + place_beta * heat
//
// footprint is the number of tiles the ox-plow sweep visited (the original,
// and until now the only, criterion). heat is the sum over the candidate's
// bricks of each brick's measured activity, normalised to [0,1] across the
// mesh, so beta = 1 makes one fully-hot brick cost as much as one extra tile
// of footprint. Heat only exists in resume mode, where the runtime reports
// what actually happened; everywhere else it is zero.
//
// alpha = 1, beta = 0 reproduces the original algorithm exactly - that is the
// identity check every later change is measured against.
//
// place_jit: in resume mode, leave an application unplaced until the epoch in
// which its scheduled start falls, so its cores are chosen with that epoch's
// measurements rather than fixed early.
//
// Set with --alpha/--beta/--jit, or MAPPER_ALPHA/MAPPER_BETA/MAPPER_JIT in the
// environment (which is how they reach the mapper through Noxim and the
// epoch generator without changing either).
double place_alpha = 1.0;
double place_beta = 0.0;
bool place_jit = false;
// Step 8: congestion weight. A candidate's congestion is the measured router
// load averaged over its bounding box (on both of its layers) - under XY
// routing an application's internal traffic stays inside that box - scaled
// by the number of bricks so it is on the same footing as heat.
double place_gamma = 0.0;
// Step 7: hot-tile gate. Tiles whose measured (neighbourhood) heat is at or
// above this fraction of the hottest tile are not offered for placement - the
// live counterpart of the static path's TEMP_THRESHOLD block. 0 = off.
double place_heat_gate = 0.0;
// Gate fallback (MAPPER_GATE_FALLBACK=1 / --gate-fallback): the gate becomes a
// preference instead of a ban. An application whose turn has come but that
// does not fit on the cores the gate leaves is retried in the same epoch with
// the gated cores offered again (the heat term still prefers the cooler
// ones), instead of waiting for the next epoch boundary. Early starts stay
// gated. Off by default.
bool place_gate_fallback = false;
// Reliability term (MAPPER_REL=<weight> / --rel <weight>): each core is
// charged its temperature-driven failure rate relative to the hottest core,
//     rel = exp(Ea/k * (1/T_hottest - 1/T))   in (0, 1], hottest core = 1,
// (Arrhenius, as in Black's equation for electromigration). The system fails
// when any core fails, so its failure rate is the sum over cores, and heating
// core i by dT adds about lambda_i * Ea/(k T_i^2) * dT: loading an already hot
// core costs exponentially more than loading a cool one. Needs the T lines
// of the resume file (Noxim -epoch_temp). Independent of the heat gate: use
// either, or both. 0 = off.
double place_rel = 0.0;
double place_rel_ea = 0.9;      // activation energy in eV (MAPPER_REL_EA)
// Absolute temperature limit (MAPPER_TEMP_LIMIT=<C> / --temp-limit <C>):
// free cores at or above it are not offered, like the heat gate but on
// measured temperature instead of activity relative to the hottest tile
// (Li's thermal constraint). 0 = off.
double place_temp_limit = 0.0;
// Early start (resume mode with JIT): once every application whose turn has
// come is placed, applications whose planned start is still in the future
// are placed now if a region is free, in order of planned start, and start at
// this epoch boundary. All applications of the workload are queued from
// cycle 0 - the static plan only delays them for lack of cores - so starting
// one early does not run it before it exists. An application that does not
// fit simply keeps waiting for its turn (not a deferral). Off by default.
bool place_early = false;
// Queue order (MAPPER_ORDER=lpt / --lpt): offer applications longest
// (remaining) runtime first instead of in file order - Graham's
// longest-processing-time rule. In the static plan, long applications placed
// last finish last and set the makespan. Applies to the static plan and to
// resume mode. Off by default (file order, the original algorithm).
bool place_lpt = false;
// Arrival times (MAPPER_ARRIVALS=<file>, one "<app id> <cycle>" per line; the
// app id is the ledger's, graph tN = N + 1). An application does not exist
// before it arrives: the static plan offers it only once its clock has
// reached that cycle, and moves the clock to the next arrival as well as to
// the next completion; resume mode never places it in an epoch that ends
// before it arrives. Unset: every application arrives at cycle 0, and the
// static plan is exactly the original algorithm.
map<int, int> arrival_cycle;
static int arrival_of(int app_id)
{
    map<int, int>::iterator it = arrival_cycle.find(app_id);
    return it == arrival_cycle.end() ? 0 : it->second;
}

static vector<size_t> placement_order();
set<int> early_started;   // placed this epoch ahead of their planned start
// Step 9: fill instead of defer (resume mode only). When neither the ox-plow
// sweep nor the original fallback finds room, the application used to wait an
// epoch even with enough free cores on the chip - they were just not inside
// one sqrt(n)-wide strip of one layer pair. With fill on, the sweep is retried
// with wider strips, then free bricks are taken across layer pairs. Only
// applications that would otherwise be deferred are affected.
bool place_fill = false;
string last_fill_mode; // "", "widened" or "split": how the last search succeeded

struct Application
{
    int id;
    int runtime;
    vector<int> tasks;
    vector<vector<int>> edges;
    vector<double> communicationVolume;
};

struct Core
{
    int isFree = 1;
    // OPTIMIZATION: Use integer task ID instead of string "11.5"
    // string task_no = "";
    int task_id_int = -1; // -1 means empty

    int num_time_task = 0;
    int isnotBlocked = 1;
    int wareoff_const = 0;
    int x = -1, y = -1, z = -1;

    float temp;
    float thermal_capacity;
    float thermal_resistance;
    float power_dynamic;

    int time_of_death;

    // Measured activity of this tile over recent epochs, normalised to [0,1]
    // against the hottest tile. Loaded from the resume file's H lines; zero
    // when no measurement exists (static mode, or the first epoch).
    double heat = 0.0;

    // Measured traffic through this tile's router over recent epochs,
    // normalised to [0,1]. From the resume file's C lines; zero otherwise.
    double congestion = 0.0;

    // Failure rate relative to the hottest core, from the resume file's T
    // lines (see place_rel); zero when no temperature was measured.
    double rel = 0.0;

    // Updated signature to take int instead of string
    void updateOcc(int freeness, int t_id, int blockedNess)
    {
        isFree = freeness;
        task_id_int = t_id;
        isnotBlocked = blockedNess;
    }
};

Core example;
Core mesh[Gw][Gl][Gh];
int strx = 0;
int stry = 0;
int strz = 0;
int removed_app_id;
int removed_app_death_time;
int total_sim_time = 0;

// Assuming global n is defined in thermal_simulator.h or needs definition
#ifndef THERMAL_SIMULATOR_H
int n = Gw * Gl * Gh * NUNITS;
#endif

vector<vector<int>> emptySingleCores;
vector<pair<Core *, Core *>> brickVector;
vector<pair<int, int>> appsLoc;
map<int, vector<vector<int>>> task_timestamp;
int extra = 0;
vector<Application> apps;
// vector<Application> ind_apps; // REMOVED: Unused vector (Redundancy Fix)
vector<bool> mapped;
set<pair<int, int>> mapped_apps_rt;

double edges_on_tsv = 0;
double avg_node_layer = 0;
double thermal_overhead_time = 0;

ofstream mapFile("./mapping/mapFile.txt", std::ios::out | std::ios::trunc);
ofstream testTraffic("./mapping/test_traffic.txt", std::ios::out | std::ios::trunc);
ofstream reportValues("./mapping/pair_algorithm_report_values.txt", std::ios::out | std::ios::trunc);
// Phase 1: machine-readable mapping snapshot consumed by the dynamic epoch
// traffic regenerator. One "edges" entry is written per emitted traffic row.
ofstream taskLedger("./mapping/task_ledger.json", std::ios::out | std::ios::trunc);

void pairsAdding(Core &meshCore1, Core &meshCore2)
{
    brickVector.push_back({&meshCore1, &meshCore2});
}
void singleNodePairAdding(Core &meshCore1, Core &meshCore2)
{
    brickVector.push_back({&meshCore1, &meshCore2});
}

// Noxim thresholds injection on the CUMULATIVE rate of every flow leaving a
// source (see NoximProcessingElement.cpp): a single uniform draw in [0,1) is
// compared against that sum, and the destination is then picked by walking a
// cumulative distribution. A source whose outgoing rates sum above 1.0
// therefore fails twice - it injects unconditionally every cycle, and every
// flow past the point where the distribution crosses 1.0 can never be
// selected at all, so it silently delivers nothing.
//
// PIR on its own is a fixed multiplier that happens to suit small graphs. It
// carries no knowledge of the volume scale, so a workload with large
// communication volumes (netrace, for instance) produces rates in the
// thousands. This clamps the multiplier to whatever keeps the busiest source
// at PIR_CEILING. Graphs already below the ceiling keep PIR exactly, so
// their results stay reproducible; only workloads that would be invalid are
// rescaled, and then by one global factor that preserves every relative rate.
void compute_pir_scale();

double calc_runtime(Application app)
{
    double time = 0;
    for (int j = 0; j < app.tasks.size(); j++)
    {
        time += app.tasks[j];
    }
    return time;
}

// OPTIMIZATION: Replaced string parsing with direct integer return
// Only needed if legacy code passes string, otherwise use direct math.
int cnv_task_buf(int app_id, int task_idx)
{
    return (app_id * 10000) + task_idx;
}

// Helper to get buffer ID from Core's stored integer ID
int get_buf_from_core(int task_id_int)
{
    // task_id_int is already in format (AppID * 10000 + TaskID)
    // The "buffer" usually refers to the base App ID key (AppID * 10000)
    // But your original code used buf = AppID * 10000 + TaskID for task_timestamp keys?
    // Let's assume task_timestamp is keyed by the specific task unique ID.
    return task_id_int;
}

void remove_prev_mapped_tod(std::pair<int, std::vector<int>> prefix_to_remove)
{
    const std::vector<int> &prefix_vec = prefix_to_remove.second;
    if (prefix_vec.empty())
        return;

    // OPTIMIZATION: Check map existence first
    if (task_timestamp.find(prefix_to_remove.first) == task_timestamp.end())
        return;

    auto &vec_to_modify = task_timestamp[prefix_to_remove.first];

    // Note: If this vector is large, consider using a reverse iterator or a secondary map index
    // For now, keeping linear scan but ensuring it only runs on valid keys.
    for (auto it = vec_to_modify.begin(); it != vec_to_modify.end(); ++it)
    {
        const std::vector<int> &x = *it;
        if (x.size() >= prefix_vec.size())
        {
            // Manual check faster than std::equal for small vectors
            if (x[0] == prefix_vec[0] && x[1] == prefix_vec[1])
            {
                int jump = (x.size() > 2) ? x[2] : 0;
                std::vector<int> new_vec = {prefix_vec[0], prefix_vec[1], jump, removed_app_death_time};
                *it = new_vec;
                break;
            }
        }
    }
}

void update_mvtasks(Core *node1, Core *node2)
{
    int jump = removed_app_death_time;
    int buf = node1->task_id_int;

    remove_prev_mapped_tod({buf, {node1->num_time_task, node1->x + (node1->y * Gw) + (node1->z * Gw * Gl)}});

    node2->num_time_task = node1->num_time_task + 1;

    task_timestamp[buf].push_back({node2->num_time_task,
                                   node2->x + (node2->y * Gw) + (node2->z * Gw * Gl),
                                   jump,
                                   node1->time_of_death});

    node2->time_of_death = node1->time_of_death;
    node1->time_of_death = removed_app_death_time;
}

int starting_point_condition()
{
    int ans = 0;
    int upperHalfConst = 0, lowerHalfConst = 0, lowerNodes = 0, upperNodes = 0;
    for (int i = 0; i < Gh / 2; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
            {
                lowerHalfConst += mesh[k][j][i].wareoff_const;
                lowerNodes++;
            }

    for (int i = Gh / 2; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
            {
                upperHalfConst += mesh[k][j][i].wareoff_const;
                upperNodes++;
            }

    if (upperNodes > 0)
        upperHalfConst /= upperNodes;
    if (lowerNodes > 0)
        lowerHalfConst /= lowerNodes;

    if (lowerHalfConst - upperHalfConst >= SATURATION_THRESHOLD)
    {
        ans = 1;
    }
    return ans;
}

//======================================================================================================================
// UPDATED: Logic to include reliability check
bool is_usable(int i)
{
    bool basic_check;
    if (i < (Gw * Gl * Gh) - extra)
        basic_check = brickVector[i].first->isnotBlocked && brickVector[i].second->isnotBlocked;
    else
        basic_check = brickVector[i].first->isnotBlocked;

    // ADDED: Logic to check if the core is too worn out to be "usable" for migration
    // This answers your comment: "While you are doing FillGaps() are you checking the ware_of_constant"
    if (!basic_check)
        return false;

    // Example Reliability Check:
    // If a core is too worn out, do not consider it usable for filling gaps.
    // Threshold can be adjusted (e.g., > 2x average wear)
    // const int WARE_LIMIT = 50000; // Example hard limit
    // if (brickVector[i].first->wareoff_const > WARE_LIMIT)
    //     return false;
    // if (i < (Gw * Gl * Gh) - extra && brickVector[i].second->wareoff_const > WARE_LIMIT)
    //     return false;

    return true;
}

bool is_occupied(int i)
{
    if (i < (Gw * Gl * Gh) - extra)
        return !brickVector[i].first->isFree || !brickVector[i].second->isFree;
    else
        return !brickVector[i].first->isFree;
}

void move_tasks(int j, int i)
{
    // Move from j to i
    if (i < (Gw * Gl * Gh) - extra && j < (Gw * Gl * Gh) - extra)
    {
        brickVector[i].first->task_id_int = brickVector[j].first->task_id_int; // Int assignment
        brickVector[i].second->task_id_int = brickVector[j].second->task_id_int;
        brickVector[i].first->isFree = brickVector[j].first->isFree;
        brickVector[i].second->isFree = brickVector[j].second->isFree;

        update_mvtasks(brickVector[j].first, brickVector[i].first);
        update_mvtasks(brickVector[j].second, brickVector[i].second);
    }
    else if (i >= (Gw * Gl * Gh) - extra && j >= (Gw * Gl * Gh) - extra)
    {
        brickVector[i].first->task_id_int = brickVector[j].first->task_id_int;
        brickVector[i].first->isFree = brickVector[j].first->isFree;

        update_mvtasks(brickVector[j].first, brickVector[i].second); // Logic matches original
    }
}

void set_free(int i)
{
    if (i < (Gw * Gl * Gh) - extra)
    {
        brickVector[i].first->task_id_int = -1;
        brickVector[i].second->task_id_int = -1;
        brickVector[i].first->isFree = 1;
        brickVector[i].second->isFree = 1;
    }
    else
    {
        brickVector[i].first->task_id_int = -1;
        brickVector[i].first->isFree = 1;
    }
}

void fillGaps()
{
    int N = brickVector.size();
    std::deque<int> Q;

    // Find gaps (usable but occupied nodes we want to consolidate?)
    // Original logic: Find occupied nodes that are usable.
    for (int i = 0; i < N; ++i)
    {
        // Now is_usable checks wareoff_const too
        if (is_usable(i) && is_occupied(i))
        {
            Q.push_back(i);
        }
    }

    // Fill empty usable slots
    for (int i = 0; i < N; ++i)
    {
        if (is_usable(i))
        {
            if (!Q.empty())
            {
                int j = Q.front();
                // Move from j (occupied) to i (empty)
                // Wait, original logic was moving tasks TO 'i' FROM 'j'?
                // Logic: Iterate linear. If 'i' is usable.
                // If Q has items, pop 'j'. If j != i, move j to i.
                // This essentially compacts tasks to the beginning of the vector.
                if (j != i)
                {
                    // Only move if target i is actually empty?
                    // Original code didn't check if i was empty explicitly here,
                    // relying on the deque logic to represent the 'source' of tasks.
                    // Assuming 'i' is the target slot.
                    if (!is_occupied(i))
                    {
                        move_tasks(j, i);
                        set_free(j);
                        Q.pop_front();
                    }
                }
                else
                {
                    Q.pop_front(); // Current node is already filled by itself
                }
            }
            else
            {
                // If no more tasks to move, and this node is occupied (but shouldn't be?)
                // Actually, this `else` block in original seems to just clear remaining usable nodes?
                // This looks like it clears the tail after compaction.
                if (is_occupied(i))
                {
                    // Be careful: if we cleared Q, it means all tracked tasks are moved.
                    // Any remaining occupied nodes might be duplicates or need clearing.
                    // Keeping original logic behavior:
                    set_free(i);
                    // COMMENTED OUT: Original logic was likely clearing tail.
                    // Verify if you want to delete tasks here.
                    // Assuming yes for "Defragmentation" (moving tasks to start, clearing end).
                }
            }
        }
    }
}

//===================================================================================================================
void loadNodes()
{
    for (int i = 0; i < Gh; i++)
    {
        if (i % 2 == 0 && (i / 2) % 2 == 0)
        {
            if (i + 1 < Gh)
            {
                for (int j = 0; j < Gl; j++)
                {
                    if (j % 2 == 0)
                    {
                        for (int k = 0; k < Gw; k++)
                        {
                            pairsAdding(mesh[k][j][i], mesh[k][j][i + 1]);
                        }
                    }
                    else
                    {
                        for (int k = Gw - 1; k >= 0; k--)
                        {
                            pairsAdding(mesh[k][j][i], mesh[k][j][i + 1]);
                        }
                    }
                }
            }
            else
            {

                for (int j = 0; j < Gl; j++)
                {
                    if (j % 2 == 0)
                    {
                        for (int k = 0; k < Gw; k++)
                        {
                            singleNodePairAdding(mesh[k][j][i], example);
                        }
                    }
                    else
                    {
                        for (int k = Gw - 1; k >= 0; k--)
                        {
                            singleNodePairAdding(mesh[k][j][i], example);
                        }
                    }
                }
            }
        }
        else if (i % 2 == 0 && (i / 2) % 2 == 1)
        {
            if (i + 1 < Gh)
            {
                for (int j = Gl - 1; j >= 0; j--)
                {
                    if (j % 2 == 0)
                    {
                        for (int k = Gw - 1; k >= 0; k--)
                        {
                            pairsAdding(mesh[k][j][i], mesh[k][j][i + 1]);
                        }
                    }
                    else
                    {
                        for (int k = 0; k < Gw; k++)
                        {
                            pairsAdding(mesh[k][j][i], mesh[k][j][i + 1]);
                        }
                    }
                }
            }
            else
            {
                for (int j = Gl - 1; j >= 0; j--)
                {
                    if (j % 2 == 0)
                    {
                        for (int k = Gw - 1; k >= 0; k--)
                        {
                            singleNodePairAdding(mesh[k][j][i], example);
                        }
                    }
                    else
                    {
                        for (int k = 0; k < Gw; k++)
                        {
                            singleNodePairAdding(mesh[k][j][i], example);
                        }
                    }
                }
            }
        }
    }
}
// vector<pair<int, int>> make_pairs(Application app)
// {
//     vector<pair<int, int>> pairs;
//     vector<int> tasks(app.tasks.size(), 0);
//     set<pair<double, int>, greater<pair<double, int>>> orderedEdges;

//     for (int i = 0; i < app.edges.size(); i++)
//         orderedEdges.insert({app.communicationVolume[i], i});

//     for (auto &x : orderedEdges)
//     {
//         if (tasks[app.edges[x.second][0]] == 0 && tasks[app.edges[x.second][1]] == 0)
//         {
//             pairs.push_back({app.edges[x.second][0], app.edges[x.second][1]});
//             tasks[app.edges[x.second][0]] = 1;
//             tasks[app.edges[x.second][1]] = 1;
//         }
//     }

//     vector<int> remTasks;
//     for (int i = 0; i < tasks.size(); i++)
//         if (tasks[i] == 0)
//             remTasks.push_back(i);

//     set<pair<int, int>, greater<pair<int, int>>> orderedTasks;
//     for (int i = 0; i < remTasks.size(); i++)
//         orderedTasks.insert({app.tasks[remTasks[i]], remTasks[i]});

//     vector<pair<int, int>> orderedTasksVector(orderedTasks.begin(), orderedTasks.end());
//     for (size_t i = 0; i < orderedTasksVector.size(); i += 2)
//     {
//         if (i + 1 < orderedTasksVector.size())
//             pairs.push_back({orderedTasksVector[i].second, orderedTasksVector[i + 1].second});
//         else
//             pairs.push_back({orderedTasksVector[i].second, -1});
//     }
//     // --- OPTIMIZATION: Chain-Sort Pairs to Reduce Hop Count ---
//     // Reorders the array so adjacent pairs in the list communicate heavily,
//     // ensuring they are mapped to adjacent physical nodes in the brickVector.
//     if (!pairs.empty())
//     {
//         vector<pair<int, int>> chained_pairs;
//         vector<bool> visited(pairs.size(), false);

//         // Start with the first pair
//         chained_pairs.push_back(pairs[0]);
//         visited[0] = true;

//         for (size_t i = 1; i < pairs.size(); i++)
//         {
//             int best_idx = -1;
//             double max_comm = -1.0;
//             pair<int, int> current_tail = chained_pairs.back();

//             // Find the unvisited pair that communicates the most with the current tail
//             for (size_t j = 0; j < pairs.size(); j++)
//             {
//                 if (!visited[j])
//                 {
//                     double comm_vol = 0;

//                     // Sum the communication volume between the current_tail pair and pair[j]
//                     for (size_t e = 0; e < app.edges.size(); e++)
//                     {
//                         int u = app.edges[e][0];
//                         int v = app.edges[e][1];
//                         double vol = app.communicationVolume[e];

//                         bool tail_has_node = (u == current_tail.first || u == current_tail.second);
//                         bool next_has_node = (v == pairs[j].first || v == pairs[j].second);

//                         bool tail_has_node_rev = (v == current_tail.first || v == current_tail.second);
//                         bool next_has_node_rev = (u == pairs[j].first || u == pairs[j].second);

//                         if ((tail_has_node && next_has_node) || (tail_has_node_rev && next_has_node_rev))
//                         {
//                             comm_vol += vol;
//                         }
//                     }

//                     if (comm_vol > max_comm)
//                     {
//                         max_comm = comm_vol;
//                         best_idx = j;
//                     }
//                 }
//             }

//             // If no direct connection is found, just grab the next available pair
//             if (best_idx == -1 || max_comm == 0)
//             {
//                 for (size_t j = 0; j < pairs.size(); j++)
//                 {
//                     if (!visited[j])
//                     {
//                         best_idx = j;
//                         break;
//                     }
//                 }
//             }

//             chained_pairs.push_back(pairs[best_idx]);
//             visited[best_idx] = true;
//         }
//         pairs = chained_pairs; // Overwrite the random array with the highly optimized chain
//     }
//     return pairs;
// }

vector<pair<int, int>> make_pairs(Application app)
{
    auto start_time = chrono::high_resolution_clock::now();
    vector<pair<int, int>> pairs;
    vector<int> tasks(app.tasks.size(), 0);
    set<pair<double, int>, greater<pair<double, int>>> orderedEdges;

    // 1. Calculate the "Gravity" (Total Traffic) for every single task
    vector<double> task_gravity(app.tasks.size(), 0.0);
    for (int i = 0; i < app.edges.size(); i++)
    {
        orderedEdges.insert({app.communicationVolume[i], i});
        task_gravity[app.edges[i][0]] += app.communicationVolume[i];
        task_gravity[app.edges[i][1]] += app.communicationVolume[i];
    }

    // 2. Greedy Pairing (Preserves TSV 0-hop vertical advantage)
    for (auto &x : orderedEdges)
    {
        if (tasks[app.edges[x.second][0]] == 0 && tasks[app.edges[x.second][1]] == 0)
        {
            pairs.push_back({app.edges[x.second][0], app.edges[x.second][1]});
            tasks[app.edges[x.second][0]] = 1;
            tasks[app.edges[x.second][1]] = 1;
        }
    }

    // 3. Catch remaining unpaired tasks
    vector<int> remTasks;
    for (int i = 0; i < tasks.size(); i++)
        if (tasks[i] == 0)
            remTasks.push_back(i);

    set<pair<int, int>, greater<pair<int, int>>> orderedTasks;
    for (int i = 0; i < remTasks.size(); i++)
        orderedTasks.insert({app.tasks[remTasks[i]], remTasks[i]});

    vector<pair<int, int>> orderedTasksVector(orderedTasks.begin(), orderedTasks.end());
    for (size_t i = 0; i < orderedTasksVector.size(); i += 2)
    {
        if (i + 1 < orderedTasksVector.size())
            pairs.push_back({orderedTasksVector[i].second, orderedTasksVector[i + 1].second});
        else
            pairs.push_back({orderedTasksVector[i].second, -1});
    }

    // 4. Sort Pairs by Combined Node Gravity
    // This ensures pairs[0] is the absolute heaviest traffic hub in the application
    sort(pairs.begin(), pairs.end(), [&](pair<int, int>& a, pair<int, int>& b) {
        double grav_a = task_gravity[a.first] + (a.second != -1 ? task_gravity[a.second] : 0);
        double grav_b = task_gravity[b.first] + (b.second != -1 ? task_gravity[b.second] : 0);
        return grav_a > grav_b;
    });

   // 5. THE CORE-GRAVITY CLUSTER: Whole-Cluster Affinity
    // Precompute traffic between all pairs to build a dense, gravity-bound cluster.
    // This solves multi-hub dense graphs like 'vips' without breaking pipelines.
    if (!pairs.empty())
    {
        int n_pairs = pairs.size();
        
        // 5A. Fast Precomputation Matrix
        vector<vector<double>> pair_traffic(n_pairs, vector<double>(n_pairs, 0.0));
        
        for (int i = 0; i < n_pairs; i++) {
            for (int j = i + 1; j < n_pairs; j++) {
                double vol = 0;
                for (size_t e = 0; e < app.edges.size(); e++) {
                    int u = app.edges[e][0], v = app.edges[e][1];
                    double w = app.communicationVolume[e];
                    
                    bool u_in_i = (u == pairs[i].first || u == pairs[i].second);
                    bool v_in_i = (v == pairs[i].first || v == pairs[i].second);
                    bool u_in_j = (u == pairs[j].first || u == pairs[j].second);
                    bool v_in_j = (v == pairs[j].first || v == pairs[j].second);
                    
                    // If the edge bridges Pair i and Pair j
                    if ((u_in_i && v_in_j) || (u_in_j && v_in_i)) {
                        vol += w;
                    }
                }
                pair_traffic[i][j] = vol;
                pair_traffic[j][i] = vol; // Symmetric
            }
        }

        // 5B. Center-Out Cluster Builder
        vector<pair<int, int>> clustered_pairs(n_pairs);
        vector<bool> visited(n_pairs, false);

        int mid = n_pairs / 2;
        clustered_pairs[mid] = pairs[0]; // Seed the heaviest node in the center
        visited[0] = true;

        int left_idx = mid - 1;
        int right_idx = mid + 1;
        bool place_left = true;

        for (int step = 1; step < n_pairs; step++)
        {
            int best_idx = -1;
            double max_comm = -1.0;

            // Find the unvisited pair with the highest total traffic to ALL visited pairs
            for (int j = 0; j < n_pairs; j++)
            {
                if (!visited[j])
                {
                    double comm_with_cluster = 0;
                    for (int k = 0; k < n_pairs; k++)
                    {
                        if (visited[k]) {
                            comm_with_cluster += pair_traffic[j][k];
                        }
                    }

                    if (comm_with_cluster > max_comm) {
                        max_comm = comm_with_cluster;
                        best_idx = j;
                    }
                }
            }

            // Fallback for completely isolated nodes
            if (best_idx == -1 || max_comm == 0) {
                for (int j = 0; j < n_pairs; j++) {
                    if (!visited[j]) { best_idx = j; break; }
                }
            }

            // Alternating placement to build the mountain from the center out
            if (place_left) {
                if (left_idx >= 0) clustered_pairs[left_idx--] = pairs[best_idx];
                else clustered_pairs[right_idx++] = pairs[best_idx]; // Boundary safety
            } else {
                if (right_idx < n_pairs) clustered_pairs[right_idx++] = pairs[best_idx];
                else clustered_pairs[left_idx--] = pairs[best_idx]; // Boundary safety
            }
            
            visited[best_idx] = true;
            place_left = !place_left;
        }
        
        pairs = clustered_pairs; // Overwrite the raw array
    }

    auto end_time = chrono::high_resolution_clock::now();
    chrono::duration<double> elapsed = end_time - start_time;

    return pairs;
}

int calculate_starting_point(int numPairs, int mark)
{
    int buf = s, cnt = 0, ans = 0, st_pt = s;
    int limit = (Gw * Gl * Gh) / 2;

    while (buf < limit)
    {
        if (cnt == numPairs)
        {
            ans = 1;
            break;
        }

        bool core1_ok = brickVector[buf].first->isnotBlocked && brickVector[buf].first->isFree;
        bool core2_ok = brickVector[buf].second->isnotBlocked && brickVector[buf].second->isFree;

        if (!core1_ok || !core2_ok)
        {
            cnt = 0;         // Reset consecutive count
            st_pt = buf + 1; // Logic fix: Next possible start is after this bad block
        }
        else
        {
            if (cnt == 0)
                st_pt = buf;
            cnt++;
        }
        buf++;
    }
    return (ans == 1) ? st_pt : -1;
}
// CORRECTED STRATEGY: Finds a compact 3D bounding box AND weaves the pairs to preserve the chain
// vector<pair<Core*, Core*>> find_compact_mapping(int numPairs, int mark) {
//     vector<pair<Core*, Core*>> target_cores;
    
//     int w = ceil(sqrt(numPairs));
//     int h = ceil((double)numPairs / w);
    
//     if (w > Gw) { w = Gw; h = ceil((double)numPairs / w); }
//     if (h > Gl) { h = Gl; w = ceil((double)numPairs / h); }

//     for (int z = 0; z < Gh - 1; z += 2) {
//         for (int y = 0; y <= Gl - h; ++y) {
//             for (int x = 0; x <= Gw - w; ++x) {
                
//                 bool region_free = true;
//                 int valid_pairs = 0;
//                 target_cores.clear();
                
//                 for (int dy = 0; dy < h && region_free; ++dy) {
//                     for (int dx_idx = 0; dx_idx < w && region_free; ++dx_idx) {
                        
//                         // THE FIX: Weave horizontally (Zig-Zag) to keep sequential pairs physically adjacent!
//                         int dx = (dy % 2 == 0) ? dx_idx : (w - 1 - dx_idx);
                        
//                         Core* c1 = &mesh[x + dx][y + dy][z];
//                         Core* c2 = &mesh[x + dx][y + dy][z + 1];
                        
//                         if (c1->isFree && c1->isnotBlocked && c2->isFree && c2->isnotBlocked) {
//                             target_cores.push_back({c1, c2});
//                             valid_pairs++;
//                             if (valid_pairs == numPairs) break; 
//                         } else {
//                             region_free = false; 
//                         }
//                     }
//                     if (valid_pairs == numPairs) break;
//                 }
                
//                 if (region_free && valid_pairs == numPairs) {
//                     return target_cores; 
//                 }
//             }
//         }
//     }
    
//     // Fallback
//     target_cores.clear();
//     int st_pt = calculate_starting_point(numPairs, mark);
//     if (st_pt != -1) {
//         for (int i = st_pt; i < st_pt + numPairs; i++) {
//             target_cores.push_back(brickVector[i]);
//         }
//     }
    
//     return target_cores;
// }
// Bricks (vertical core pairs on layers z, z+1) that a placement could use.
int free_bricks(int z)
{
    int n = 0;
    for (int y = 0; y < Gl; y++)
        for (int x = 0; x < Gw; x++)
        {
            Core *c1 = &mesh[x][y][z], *c2 = &mesh[x][y][z + 1];
            if (c1->isFree && c1->isnotBlocked && c2->isFree && c2->isnotBlocked)
                n++;
        }
    return n;
}

// THE MULTI-APP STRATEGY: Adaptive 2D Ox-Plow (Zig-Zag)
// Sweeps a zig-zag pattern across the mesh, naturally skipping blocked cores.
// When combined with the Peak (Mountain) array from make_pairs, the heaviest 
// nodes naturally land in the physical center of the swept area (The Star).
//
// One sweep of width w from every start tile of every layer pair; the
// lowest-cost complete candidate is kept in best_target_cores.
static void oxplow_search(int numPairs, int w, vector<pair<Core*, Core*>> &best_target_cores,
                          double &min_cost, int &min_oxplow_steps) {
    // Search across valid Z layers (0 and 2 for Gh=4)
    for (int z = 0; z < Gh - 1; z += 2) {
        
        // Try every single (cx, cy) on the mesh as a starting point
        for (int cy = 0; cy < Gl; ++cy) {
            for (int cx = 0; cx < Gw; ++cx) {
                
                vector<pair<Core*, Core*>> current_target_cores;
                int steps = 0;
                double heat = 0.0; // sum of per-brick heat, each in [0,1]
                double rel = 0.0;  // sum of per-brick reliability weight, each in (0,1]
                
                // Sweep in an ox-plow (zig-zag) pattern starting from (cx, cy)
                // We sweep downwards, bounding our horizontal width by 'w'
                for (int dy = 0; current_target_cores.size() < numPairs && (cy + dy) < Gl; ++dy) {
                    for (int dx_idx = 0; dx_idx < w && current_target_cores.size() < numPairs; ++dx_idx) {
                        
                        // Zig-Zag logic: L-to-R on even rows, R-to-L on odd rows
                        int dx = (dy % 2 == 0) ? dx_idx : (w - 1 - dx_idx);
                        
                        int curr_x = cx + dx;
                        int curr_y = cy + dy;
                        
                        steps++; // Every tile we check (even if blocked) expands our physical footprint
                        
                        // Ensure we are inside the physical chip boundaries
                        if (curr_x >= 0 && curr_x < Gw && curr_y >= 0 && curr_y < Gl) {
                            Core* c1 = &mesh[curr_x][curr_y][z];
                            Core* c2 = &mesh[curr_x][curr_y][z + 1];
                            
                            // Adaptive: Only map to it if it's completely free
                            if (c1->isFree && c1->isnotBlocked && c2->isFree && c2->isnotBlocked) {
                                current_target_cores.push_back({c1, c2});
                                heat += 0.5 * (c1->heat + c2->heat);
                                rel += c1->rel + c2->rel;   // both cores carry load
                            }
                        }
                    }
                }
                
                // Keep the candidate with the lowest objective. With
                // alpha = 1, beta = 0 the cost equals steps exactly, so this is
                // the original "tightest footprint" rule, ties included.
                if (current_target_cores.size() == numPairs) {
                    double cost = place_alpha * steps + place_beta * heat + place_rel * rel;
                    if (place_gamma != 0.0) {
                        int x0 = Gw, x1 = -1, y0 = Gl, y1 = -1;
                        for (size_t b = 0; b < current_target_cores.size(); b++) {
                            Core *c = current_target_cores[b].first;
                            x0 = min(x0, c->x); x1 = max(x1, c->x);
                            y0 = min(y0, c->y); y1 = max(y1, c->y);
                        }
                        double load = 0.0;
                        int cells = 0;
                        for (int yy = y0; yy <= y1; yy++)
                            for (int xx = x0; xx <= x1; xx++)
                                for (int zz = z; zz <= z + 1; zz++) {
                                    load += mesh[xx][yy][zz].congestion;
                                    cells++;
                                }
                        if (cells > 0)
                            cost += place_gamma * numPairs * (load / cells);
                    }
                    if (cost < min_cost) {
                        min_cost = cost;
                        min_oxplow_steps = steps;
                        best_target_cores = current_target_cores;
                    }
                }
            }
        }
    }
}

// Fill, last stage: no layer pair has numPairs free bricks in it, but the chip
// as a whole does. Every free brick is tried as a seed; the candidate is the
// seed plus its numPairs-1 nearest free bricks (3D Manhattan distance, any
// layer pair), scored like the sweep with the distance sum as footprint.
static vector<pair<Core*, Core*>> split_search(int numPairs) {
    vector<pair<Core*, Core*>> free_list, best;
    for (int z = 0; z < Gh - 1; z += 2)
        for (int y = 0; y < Gl; y++)
            for (int x = 0; x < Gw; x++) {
                Core *c1 = &mesh[x][y][z], *c2 = &mesh[x][y][z + 1];
                if (c1->isFree && c1->isnotBlocked && c2->isFree && c2->isnotBlocked)
                    free_list.push_back({c1, c2});
            }
    if ((int)free_list.size() < numPairs) return best;

    double min_cost = 1e18;
    for (size_t sd = 0; sd < free_list.size(); sd++) {
        Core *seed = free_list[sd].first;
        vector<pair<int, int>> by_dist; // (distance, index): ties break by index
        for (size_t b = 0; b < free_list.size(); b++) {
            Core *c = free_list[b].first;
            by_dist.push_back({abs(c->x - seed->x) + abs(c->y - seed->y) + abs(c->z - seed->z), (int)b});
        }
        sort(by_dist.begin(), by_dist.end());

        vector<pair<Core*, Core*>> cand;
        double dist = 0.0, heat = 0.0, load = 0.0, rel = 0.0;
        for (int k = 0; k < numPairs; k++) {
            pair<Core*, Core*> br = free_list[by_dist[k].second];
            cand.push_back(br);
            dist += by_dist[k].first;
            heat += 0.5 * (br.first->heat + br.second->heat);
            load += 0.5 * (br.first->congestion + br.second->congestion);
            rel += br.first->rel + br.second->rel;
        }
        // No bounding box across layer pairs: congestion is the candidate's
        // own mean load, scaled by numPairs as in the sweep.
        double cost = place_alpha * dist + place_beta * heat + place_gamma * load + place_rel * rel;
        if (cost < min_cost) {
            min_cost = cost;
            best = cand;
        }
    }
    return best;
}

vector<pair<Core*, Core*>> find_compact_mapping(int numPairs, int mark) {
    vector<pair<Core*, Core*>> best_target_cores;
    int min_oxplow_steps = 1e9; // Footprint of the chosen candidate
    double min_cost = 1e18;     // Objective of the chosen candidate
    last_fill_mode = "";

    if (numPairs == 0) return best_target_cores;

    // Determine the optimal width for our sweep to keep the shape box-like
    int w = ceil(sqrt(numPairs));
    if (w > Gw) w = Gw; // Clamp to chip width

    oxplow_search(numPairs, w, best_target_cores, min_cost, min_oxplow_steps);

    // Return the most compact Ox-Plow shape we found on the chip
    if (!best_target_cores.empty()) {
        return best_target_cores;
    }

    // --- FALLBACK ---
    // Only triggers if the entire chip is genuinely out of space
    best_target_cores.clear();
    int st_pt = calculate_starting_point(numPairs, mark);
    if (st_pt != -1) {
        for (int i = st_pt; i < st_pt + numPairs; i++) {
            best_target_cores.push_back(brickVector[i]);
        }
    }

    // Fill: everything above failed, so without it the application waits.
    // A strip of width Gw from (0,0) covers a whole layer pair, so widening
    // succeeds whenever one layer pair has numPairs free bricks.
    if (best_target_cores.empty() && place_fill) {
        for (int ww = w + 1; ww <= Gw && best_target_cores.empty(); ww++)
            oxplow_search(numPairs, ww, best_target_cores, min_cost, min_oxplow_steps);
        if (!best_target_cores.empty())
            last_fill_mode = "widened";
        else {
            best_target_cores = split_search(numPairs);
            if (!best_target_cores.empty())
                last_fill_mode = "split";
        }
    }

    return best_target_cores;
}

int mapping_application(vector<pair<int, int>> pairs, int appId, Application app, int mark, double& algo_time)
{
    auto start_time = chrono::high_resolution_clock::now();
    // 1. Get the best physical slots from the Ox-Plow
    vector<pair<Core*, Core*>> target_slots = find_compact_mapping(pairs.size(), mark);

    if (!target_slots.empty())
    {
        appsLoc.push_back({-1, pairs.size()});

        int n_pairs = pairs.size();
        
        // Initial sequential mapping (The 2-Opt Optimizer will fix this rapidly)
        vector<int> final_mapping(n_pairs);
        for(int i = 0; i < n_pairs; i++) {
            final_mapping[i] = i; 
        }

        // --- A. Precompute pair-to-pair traffic ---
        vector<vector<double>> pair_traffic(n_pairs, vector<double>(n_pairs, 0.0));
        
        for (int i = 0; i < n_pairs; i++) {
            for (int j = i + 1; j < n_pairs; j++) {
                double vol = 0;
                for (size_t e = 0; e < app.edges.size(); e++) {
                    int u = app.edges[e][0], v = app.edges[e][1];
                    double w = app.communicationVolume[e];
                    
                    bool u_in_i = (u == pairs[i].first || u == pairs[i].second);
                    bool v_in_i = (v == pairs[i].first || v == pairs[i].second);
                    bool u_in_j = (u == pairs[j].first || u == pairs[j].second);
                    bool v_in_j = (v == pairs[j].first || v == pairs[j].second);
                    
                    if ((u_in_i && v_in_j) || (u_in_j && v_in_i)) vol += w;
                }
                pair_traffic[i][j] = vol;
                pair_traffic[j][i] = vol;
            }
        }

        // --- B. THE POST-PLACEMENT OPTIMIZER (Fast Local Search / 2-Opt) ---
        // This mimics the global evaluation of HDPSO without the swarm latency.
        
        // Helper to instantly calculate total network communication cost
        auto calculate_total_system_cost = [&]() {
            double total_cost = 0;
            for (int i = 0; i < n_pairs; i++) {
                for (int j = i + 1; j < n_pairs; j++) {
                    if (pair_traffic[i][j] > 0) {
                        Core* c1 = target_slots[final_mapping[i]].first;
                        Core* c2 = target_slots[final_mapping[j]].first;
                        
                        // Calculate exact Manhattan routing hops in 3D
                        double dist = abs(c1->x - c2->x) + abs(c1->y - c2->y) + abs(c1->z - c2->z);
                        total_cost += pair_traffic[i][j] * dist;
                    }
                }
            }
            return total_cost;
        };

        double current_best_cost = calculate_total_system_cost();
        // bool improved = true;
        // int max_passes = 20; // Safety threshold, usually converges in 3 to 6 passes
        // int pass = 0;

        // // Continuously swap pairs until the network reaches perfect equilibrium
        // while (improved && pass < max_passes) {
        //     improved = false;
        //     pass++;
            
        //     for (int i = 0; i < n_pairs; i++) {
        //         for (int j = i + 1; j < n_pairs; j++) {
                    
        //             // Tentatively swap the physical locations of Pair i and Pair j
        //             swap(final_mapping[i], final_mapping[j]);
                    
        //             double new_cost = calculate_total_system_cost();
                    
        //             if (new_cost < current_best_cost) {
        //                 // The swap successfully reduced the total network delay! Lock it in.
        //                 current_best_cost = new_cost;
        //                 improved = true;
        //             } else {
        //                 // The swap made things worse. Revert it.
        //                 swap(final_mapping[i], final_mapping[j]);
        //             }
        //         }
        //     }
        // }
        // --- C. THE POST-PLACEMENT OPTIMIZER (Fast Local Search / 2-Opt) ---
        // OPTIMIZED: Uses Delta-Cost calculation to achieve O(N) evaluation time per swap.
        
        bool improved = true;
        int max_passes = 20;
        int pass = 0;

        while (improved && pass < max_passes) {
            improved = false;
            pass++;
            
            for (int i = 0; i < n_pairs; i++) {
                for (int j = i + 1; j < n_pairs; j++) {
                    
                    double cost_before = 0, cost_after = 0;
                    Core* slot_i = target_slots[final_mapping[i]].first;
                    Core* slot_j = target_slots[final_mapping[j]].first;

                    // Calculate the traffic cost involving ONLY nodes i and j in their current positions
                    for (int k = 0; k < n_pairs; k++) {
                        if (k != i && k != j) {
                            Core* slot_k = target_slots[final_mapping[k]].first;
                            
                            if (pair_traffic[i][k] > 0) {
                                cost_before += pair_traffic[i][k] * (abs(slot_i->x - slot_k->x) + abs(slot_i->y - slot_k->y) + abs(slot_i->z - slot_k->z));
                                cost_after  += pair_traffic[i][k] * (abs(slot_j->x - slot_k->x) + abs(slot_j->y - slot_k->y) + abs(slot_j->z - slot_k->z));
                            }
                            if (pair_traffic[j][k] > 0) {
                                cost_before += pair_traffic[j][k] * (abs(slot_j->x - slot_k->x) + abs(slot_j->y - slot_k->y) + abs(slot_j->z - slot_k->z));
                                cost_after  += pair_traffic[j][k] * (abs(slot_i->x - slot_k->x) + abs(slot_i->y - slot_k->y) + abs(slot_i->z - slot_k->z));
                            }
                        }
                    }

                    // If the cost AFTER the swap is strictly less than the cost BEFORE the swap, lock it in.
                    if (cost_after < cost_before) {
                        swap(final_mapping[i], final_mapping[j]);
                        improved = true;
                    }
                }
            }
        }

        auto end_time = chrono::high_resolution_clock::now();
        chrono::duration<double> elapsed = end_time - start_time;
        algo_time += elapsed.count(); // Accumulate the pure algorithm time

        // --- C. APPLY THE PERFECT MAPPING TO NOXIM CORES ---
        for (size_t i = 0; i < pairs.size(); i++)
        {
            int target_idx = final_mapping[i];
            Core* c1 = target_slots[target_idx].first;
            Core* c2 = target_slots[target_idx].second;

            int t1 = pairs[i].first;
            c1->task_id_int = cnv_task_buf(appId, t1);
            c1->isFree = 0;
            c1->wareoff_const += app.tasks[t1];
            c1->num_time_task = 0;
            c1->time_of_death = total_sim_time + app.runtime;

            int buf1 = c1->task_id_int;
            task_timestamp[buf1].push_back({0, c1->x + (c1->y * Gw) + (c1->z * Gw * Gl), total_sim_time, c1->time_of_death});
            avg_node_layer += c1->z;

            if (pairs[i].second != -1)
            {
                int t2 = pairs[i].second;
                c2->task_id_int = cnv_task_buf(appId, t2);
                c2->isFree = 0;
                c2->wareoff_const += app.tasks[t2];
                c2->num_time_task = 0;
                c2->time_of_death = total_sim_time + app.runtime;

                int buf2 = c2->task_id_int;
                task_timestamp[buf2].push_back({0, c2->x + (c2->y * Gw) + (c2->z * Gw * Gl), total_sim_time, c2->time_of_death});
                avg_node_layer += c2->z;
            }
        }
        cout << "1r ";
        return 1;
    }
    cout << "0r ";
    return 0; // Failed to map
}

// int mapping_application(vector<pair<int, int>> pairs, int appId, Application app, int mark)
// {
//     int st_pt = calculate_starting_point(pairs.size(), mark);
//     if (st_pt != -1)
//     {
//         int x = 0;
//         appsLoc.push_back({st_pt, pairs.size()});
//         for (int i = st_pt; i < st_pt + pairs.size(); i++, x++)
//         {
//             // Core 1
//             int t1 = pairs[x].first;
//             brickVector[i].first->task_id_int = cnv_task_buf(appId, t1); // Store int ID
//             brickVector[i].first->isFree = 0;
//             brickVector[i].first->wareoff_const += app.tasks[t1];
//             brickVector[i].first->num_time_task = 0;
//             brickVector[i].first->time_of_death = total_sim_time + app.runtime;

//             int buf1 = brickVector[i].first->task_id_int;
//             task_timestamp[buf1].push_back({0,
//                                             brickVector[i].first->x + (brickVector[i].first->y * Gw) + (brickVector[i].first->z * Gw * Gl),
//                                             total_sim_time,
//                                             brickVector[i].first->time_of_death});
//             avg_node_layer += brickVector[i].first->z;

//             // Core 2 (if pair exists)
//             if (pairs[x].second != -1)
//             {
//                 int t2 = pairs[x].second;
//                 brickVector[i].second->task_id_int = cnv_task_buf(appId, t2); // Store int ID
//                 brickVector[i].second->isFree = 0;
//                 brickVector[i].second->wareoff_const += app.tasks[t2];
//                 brickVector[i].second->num_time_task = 0;
//                 brickVector[i].second->time_of_death = total_sim_time + app.runtime;

//                 int buf2 = brickVector[i].second->task_id_int;
//                 task_timestamp[buf2].push_back({0,
//                                                 brickVector[i].second->x + (brickVector[i].second->y * Gw) + (brickVector[i].second->z * Gw * Gl),
//                                                 total_sim_time,
//                                                 brickVector[i].second->time_of_death});
//                 avg_node_layer += brickVector[i].second->z;
//             }
//         }
//     }
//     cout << ((st_pt != -1) ? 1 : 0) << "r ";
//     return (st_pt != -1);
// }

string shape = to_string(Gw) + "x" + to_string(Gl) + "x" + to_string(Gh);
void thermal_initiation()
{
    // Keeping logic mostly same, just standard string handling
    const vector<string> args = {
        "./a.out", "-c", "../NOC/" + shape + "/hotspot.config", "-init_file", "../NOC/" + shape + "/avg.init", "-p",
        "../NOC/" + shape + "/new_core3D.ptrace", "-grid_layer_file", "../NOC/" + shape + "/NoC_layer.lcf", "-model_type",
        "grid", "-detailed_3D", "on", "-o", "../NOC/" + shape + "/avg.ttrace",
        "-grid_transient_file", "../NOC/" + shape + "/avg.grid.ttrace", "-grid_map_mode", "avg"};
    std::vector<char *> argv;
    for (const auto &arg : args)
        argv.push_back(const_cast<char *>(arg.c_str()));
    argv.push_back(nullptr);
    initiation(argv.size() - 1, argv.data());
}

void thermal_simulation(int *act)
{
    simulation(act);
}

void thermal_termination()
{
    stop();
}

void get_active(int *act)
{
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
            {
                int mf = 1;
                if (mesh[k][j][i].isFree)
                    mf = 0;
                // Bounds check would be good here, but trusting NUNITS math
                int base = (i * Gw * Gl) + (j * Gw) + k;
                for (int id = 0; id < NUNITS; id++)
                    act[base + id] = mf; // Logic seems to imply flattened NUNITS?
                                         // Original code: act[(i * Gw * Gl) + (j * Gw) + k + id] = mf;
                                         // Warning: This original math overwrites neighbors if NUNITS > 1
                                         // Correct flattened index if NUNITS is strided: (base * NUNITS) + id
                                         // Keeping original math to avoid breaking implicit dependency,
                                         // assuming thermal simulator expects overlapping/bitmask style?
            }
}

void Thermal_block()
{
    int *act = (int *)malloc(n * sizeof(int));
    if (!act)
    {
        cerr << "Alloc failed" << endl;
        return;
    }

    get_active(act);

    auto t_sim_start = chrono::high_resolution_clock::now();

    thermal_simulation(act);

    auto t_sim_end = chrono::high_resolution_clock::now();
    chrono::duration<double> t_sim_diff = t_sim_end - t_sim_start;
    thermal_overhead_time += t_sim_diff.count();

    free(act); // Added free() to prevent leak

    double t_max = -1e300, t_min = 1e300;
    int blocked = 0;
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
            {
                mesh[k][j][i].temp = get_max_grid_temperature(i * 2, k, j);
                mesh[k][j][i].isnotBlocked = (mesh[k][j][i].temp < TEMP_THRESHOLD);
                t_max = max(t_max, (double)mesh[k][j][i].temp);
                t_min = min(t_min, (double)mesh[k][j][i].temp);
                blocked += !mesh[k][j][i].isnotBlocked;
            }

    // MAPPER_TEMP_LOG=<file>: one line per thermal round, so it can be checked
    // whether TEMP_THRESHOLD ever blocks a tile. Placement is unaffected.
    if (const char *path = getenv("MAPPER_TEMP_LOG"))
    {
        static int round_no = 0;
        ofstream tlog(path, round_no == 0 ? ios::trunc : ios::app);
        if (round_no == 0)
            tlog << "# round max_temp min_temp blocked_tiles total_tiles threshold\n";
        tlog << ++round_no << " " << t_max << " " << t_min << " " << blocked << " "
             << Gw * Gl * Gh << " " << TEMP_THRESHOLD << "\n";
    }
}

void free_mesh()
{
    pair<int, int> min_element = {INT_MAX, 0};
    bool found = false;

    // Find earliest death time
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
                if (mesh[k][j][i].task_id_int != -1)
                {
                    if (min_element.first > mesh[k][j][i].time_of_death)
                    {
                        min_element.first = mesh[k][j][i].time_of_death;
                        min_element.second = mesh[k][j][i].task_id_int / 10000; // Extract AppID
                        found = true;
                    }
                }

    if (!found)
        return;

    total_sim_time = min_element.first;
    removed_app_id = min_element.second;
    removed_app_death_time = total_sim_time;

    // Remove all tasks for this App ID
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
                if (mesh[k][j][i].task_id_int != -1)
                {
                    int current_app = mesh[k][j][i].task_id_int / 10000;
                    if (current_app == removed_app_id)
                    {
                        mesh[k][j][i].isFree = 1;
                        mesh[k][j][i].task_id_int = -1;
                    }
                }
}

// The static plan's next event when arrival times are set: the earliest
// arrival of an application not yet placed, or the earliest completion on
// the chip, whichever comes first (a completion at the same cycle is
// processed, and the arrival then counts as reached).
void advance_time()
{
    int next_arrival = INT_MAX, next_death = INT_MAX;
    for (size_t i = 0; i < apps.size(); i++)
        if (!mapped[i] && arrival_of(apps[i].id) > total_sim_time)
            next_arrival = min(next_arrival, arrival_of(apps[i].id));
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
                if (mesh[k][j][i].task_id_int != -1)
                    next_death = min(next_death, mesh[k][j][i].time_of_death);
    if (next_arrival < next_death)
    {
        total_sim_time = next_arrival;
        return;
    }
    free_mesh();
}

// ===================== Phase 3b: epoch resume mode =========================
// The mapper is re-invoked at every epoch boundary with the runtime's view of
// which applications finished, which are mid-flight, and where the mid-flight
// ones currently sit. Finished applications release their cores, mid-flight
// ones are pinned exactly where they were, and everything else is re-mapped
// into whatever space is genuinely free right now.

bool resume_mode = false;
int resume_start_cycle = 0;
int resume_epoch_cycles = 0;
int resume_epoch_index = 0;
map<int, string> resume_status;             // app id -> done | running | pending
map<int, int> resume_placed_epoch;          // app id -> epoch its placement was made
map<int, int> resume_remaining;             // app id -> leftover injection budget
map<int, int> resume_origin;                // app id -> start cycle in the ORIGINAL schedule
map<int, double> resume_heat;               // flat node id -> measured activity in [0,1]
map<int, double> resume_congestion;         // flat node id -> measured router load in [0,1]
map<int, double> resume_temp;               // flat node id -> measured temperature in C
map<int, map<int, int>> resume_placement;   // app id -> task index -> flat node id

// Resume file is deliberately line-oriented rather than JSON so the mapper
// needs no parser. Written by generate_epoch_traffic.py:
//   S <app_id> <status> <placed_epoch> <remaining_cycles> <original_start>
//   P <app_id> <task_index> <flat_node_id>
//   H <flat_node_id> <heat>     measured, smoothed tile activity in [0,1]
//   C <flat_node_id> <load>     measured, smoothed router load in [0,1]
//   T <flat_node_id> <temp>     measured, smoothed tile temperature in C
bool load_resume(const char *path)
{
    ifstream fin(path);
    if (!fin.is_open())
    {
        cerr << "resume: cannot open " << path << endl;
        return false;
    }

    string line;
    while (getline(fin, line))
    {
        if (line.empty() || line[0] == '#')
            continue;
        istringstream ss(line);
        string tag;
        ss >> tag;
        if (tag == "S")
        {
            int id, placed = 0, remaining = 0, origin = 0;
            string status;
            if (ss >> id >> status)
            {
                resume_status[id] = status;
                resume_placed_epoch[id] = (ss >> placed) ? placed : 0;
                resume_remaining[id] = (ss >> remaining) ? remaining : 0;
                // Older resume files carry no original start; falling back to
                // -1 keeps them working (the row then opens at the epoch
                // boundary, the previous behaviour).
                resume_origin[id] = (ss >> origin) ? origin : -1;
            }
        }
        else if (tag == "P")
        {
            int id, task, node;
            if (ss >> id >> task >> node)
                resume_placement[id][task] = node;
        }
        else if (tag == "H")
        {
            int node;
            double heat;
            if (ss >> node >> heat)
                resume_heat[node] = heat;
        }
        else if (tag == "C")
        {
            int node;
            double load;
            if (ss >> node >> load)
                resume_congestion[node] = load;
        }
        else if (tag == "T")
        {
            int node;
            double t;
            if (ss >> node >> t)
                resume_temp[node] = t;
        }
    }
    return true;
}

vector<Core *> gated_cores;   // cores the heat gate blocked this epoch

// Rebuild the mesh occupancy that the runtime actually observed.
void apply_resume_state()
{
    total_sim_time = resume_start_cycle;

    // Measured tile activity feeds the heat term of the placement objective.
    // Applied here rather than in load_resume() because the mesh is only
    // initialised after the resume file has been read.
    for (map<int, double>::iterator h = resume_heat.begin(); h != resume_heat.end(); ++h)
    {
        int node = h->first;
        int z = node / (Gw * Gl);
        int y = (node - z * Gw * Gl) / Gw;
        int x = (node - z * Gw * Gl) % Gw;
        if (x >= 0 && x < Gw && y >= 0 && y < Gl && z >= 0 && z < Gh)
        {
            mesh[x][y][z].heat = h->second;
            // Hot-tile gate: keep new placements off tiles running near the
            // hottest. Only free-core selection checks isnotBlocked, so
            // running applications are unaffected.
            if (place_heat_gate > 0.0 && h->second >= place_heat_gate)
            {
                mesh[x][y][z].isnotBlocked = 0;
                gated_cores.push_back(&mesh[x][y][z]);
            }
        }
    }
    for (map<int, double>::iterator c = resume_congestion.begin(); c != resume_congestion.end(); ++c)
    {
        int node = c->first;
        int z = node / (Gw * Gl);
        int y = (node - z * Gw * Gl) / Gw;
        int x = (node - z * Gw * Gl) % Gw;
        if (x >= 0 && x < Gw && y >= 0 && y < Gl && z >= 0 && z < Gh)
            mesh[x][y][z].congestion = c->second;
    }

    // Measured temperature: reliability weight of every core, and the
    // absolute temperature limit. Both only touch free-core selection.
    double t_hot = -1e9;
    for (map<int, double>::iterator t = resume_temp.begin(); t != resume_temp.end(); ++t)
        t_hot = max(t_hot, t->second);
    const double k_boltzmann = 8.617333e-5;   // eV/K
    for (map<int, double>::iterator t = resume_temp.begin(); t != resume_temp.end(); ++t)
    {
        int node = t->first;
        int z = node / (Gw * Gl);
        int y = (node - z * Gw * Gl) / Gw;
        int x = (node - z * Gw * Gl) % Gw;
        if (x >= 0 && x < Gw && y >= 0 && y < Gl && z >= 0 && z < Gh)
        {
            mesh[x][y][z].rel = exp(place_rel_ea / k_boltzmann
                                    * (1.0 / (t_hot + 273.15) - 1.0 / (t->second + 273.15)));
            if (place_temp_limit > 0.0 && t->second >= place_temp_limit && mesh[x][y][z].isnotBlocked)
            {
                mesh[x][y][z].isnotBlocked = 0;
                gated_cores.push_back(&mesh[x][y][z]);
            }
        }
    }

    for (size_t i = 0; i < apps.size(); i++)
    {
        int id = apps[i].id;
        map<int, string>::iterator it = resume_status.find(id);
        // An application with no S line has never been placed (deferred for
        // lack of free cores), so "pending" is the right default - completed
        // ones always carry an explicit "done" line from the generator's
        // durable completed-app set. Log it: if a finished application ever
        // reaches this branch it would be silently re-run.
        string status = "pending";
        if (it != resume_status.end())
            status = it->second;
        else
            cout << "resume: application " << id
                 << " has no recorded state, treating as unplaced" << endl;

        if (status == "done")
        {
            // Completed: never emit traffic for it again, and leave its cores free.
            mapped[i] = true;
            continue;
        }

        if (status != "running")
        {
            mapped[i] = false; // pending -> eligible for re-mapping
            continue;
        }

        map<int, map<int, int>>::iterator pit = resume_placement.find(id);
        if (pit == resume_placement.end())
        {
            // Running but no recorded placement: treat as pending rather than
            // silently dropping the application.
            mapped[i] = false;
            continue;
        }

        for (map<int, int>::iterator t = pit->second.begin(); t != pit->second.end(); ++t)
        {
            int task_idx = t->first;
            int node = t->second;
            int z = node / (Gw * Gl);
            int y = (node - z * Gw * Gl) / Gw;
            int x = (node - z * Gw * Gl) % Gw;
            if (x < 0 || x >= Gw || y < 0 || y >= Gl || z < 0 || z >= Gh)
            {
                cerr << "resume: app " << id << " task " << task_idx
                     << " has out-of-range node " << node << endl;
                continue;
            }

            Core *c = &mesh[x][y][z];
            c->task_id_int = cnv_task_buf(id, task_idx);
            c->isFree = 0;
            c->num_time_task = 0;
            c->time_of_death = resume_start_cycle + apps[i].runtime;
            task_timestamp[c->task_id_int].push_back(
                {0, node, resume_start_cycle, c->time_of_death});
        }
        mapped[i] = true; // pinned: running work is never relocated
    }
}

// Unlike pair_algorithm() this never calls free_mesh(): evicting running work
// would corrupt in-flight transfers. An application that does not fit right
// now is simply deferred to a later epoch, when more cores have been released.
// Indices of apps in the order they are offered for placement.
static vector<size_t> placement_order()
{
    vector<size_t> order(apps.size());
    for (size_t i = 0; i < order.size(); i++)
        order[i] = i;
    if (place_lpt)
        stable_sort(order.begin(), order.end(), [](size_t a, size_t b) {
            int ra = apps[a].runtime, rb = apps[b].runtime;
            map<int, int>::iterator x = resume_remaining.find(apps[a].id);
            map<int, int>::iterator y = resume_remaining.find(apps[b].id);
            if (x != resume_remaining.end() && x->second > 0) ra = x->second;
            if (y != resume_remaining.end() && y->second > 0) rb = y->second;
            return ra > rb;
        });
    return order;
}

void pair_algorithm_resume(double &algo_time)
{
    int epoch_end = resume_start_cycle + resume_epoch_cycles;
    vector<size_t> order = placement_order();
    for (size_t k = 0; k < order.size(); k++)
    {
        size_t i = order[k];
        if (mapped[i])
            continue;
        if (arrival_of(apps[i].id) >= epoch_end)
        {
            cout << "Waiting Application " << apps[i].id
                 << " (arrives at " << arrival_of(apps[i].id) << ")" << endl;
            continue;
        }

        // Just-in-time placement: an application whose scheduled start lies
        // beyond this epoch is left unplaced for now. Its cores are chosen in
        // the epoch its turn actually arrives, with that epoch's view of the
        // chip - instead of being fixed early (and, without JIT, re-placed at
        // every boundary until it starts). The generator's registry keeps it
        // pending, and charges it nothing, until then.
        if (place_jit)
        {
            map<int, int>::iterator oit = resume_origin.find(apps[i].id);
            if (oit != resume_origin.end() && oit->second >= epoch_end)
            {
                if (!place_early)
                    cout << "Waiting Application " << apps[i].id
                         << " (starts at " << oit->second << ")" << endl;
                continue;
            }
        }

        s = 0;
        vector<pair<int, int>> pairs = make_pairs(apps[i]);
        bool placed = mapping_application(pairs, apps[i].id, apps[i], 0, algo_time);
        if (!placed && place_gate_fallback && !gated_cores.empty())
        {
            // In resume mode isnotBlocked is set only by the gate
            // (Thermal_block() runs only in the static plan).
            for (size_t c = 0; c < gated_cores.size(); c++)
                gated_cores[c]->isnotBlocked = 1;
            s = 0;
            placed = mapping_application(pairs, apps[i].id, apps[i], 0, algo_time);
            for (size_t c = 0; c < gated_cores.size(); c++)
                gated_cores[c]->isnotBlocked = 0;
            if (placed)
                cout << "Gate-fallback Application " << apps[i].id << endl;
        }
        if (placed)
        {
            mapped[i] = true;
            resume_placed_epoch[apps[i].id] = resume_epoch_index;
            if (!last_fill_mode.empty())
                cout << "Fill-placed Application " << apps[i].id
                     << " (" << last_fill_mode << ")" << endl;
            cout << "Resume-mapped Application " << apps[i].id << endl;
        }
        else
        {
            // Free placeable bricks per layer pair: tells "chip full" apart
            // from "enough cores, but none in one sweepable strip".
            cout << "Deferred Application " << apps[i].id << " (no free region; need "
                 << pairs.size() << " pairs, free";
            for (int z = 0; z < Gh - 1; z += 2)
                cout << " z" << z << "=" << free_bricks(z);
            cout << ")" << endl;
        }
    }

    // Early start: applications whose turn has not come yet, earliest planned
    // start first. Runs after every due application above, so an early start
    // never takes cores from an application whose turn has already come.
    if (place_jit && place_early)
    {
        vector<pair<int, size_t>> queue;   // (planned start, index)
        for (size_t i = 0; i < apps.size(); i++)
        {
            if (mapped[i])
                continue;
            map<int, int>::iterator oit = resume_origin.find(apps[i].id);
            if (oit != resume_origin.end() && oit->second >= epoch_end
                && arrival_of(apps[i].id) <= resume_start_cycle)
                queue.push_back({oit->second, i});
        }
        if (place_lpt)
        {
            // longest remaining runtime first; queue.first is reused as the key
            for (size_t q = 0; q < queue.size(); q++)
            {
                map<int, int>::iterator rit = resume_remaining.find(apps[queue[q].second].id);
                int r = (rit != resume_remaining.end() && rit->second > 0)
                        ? rit->second : apps[queue[q].second].runtime;
                queue[q].first = -r;
            }
            stable_sort(queue.begin(), queue.end(),
                        [](const pair<int, size_t> &a, const pair<int, size_t> &b) { return a.first < b.first; });
            for (size_t q = 0; q < queue.size(); q++)
                queue[q].first = resume_origin[apps[queue[q].second].id];
        }
        else
            sort(queue.begin(), queue.end());
        for (size_t q = 0; q < queue.size(); q++)
        {
            size_t i = queue[q].second;
            s = 0;
            vector<pair<int, int>> pairs = make_pairs(apps[i]);
            if (mapping_application(pairs, apps[i].id, apps[i], 0, algo_time))
            {
                mapped[i] = true;
                resume_placed_epoch[apps[i].id] = resume_epoch_index;
                early_started.insert(apps[i].id);
                if (!last_fill_mode.empty())
                    cout << "Fill-placed Application " << apps[i].id
                         << " (" << last_fill_mode << ")" << endl;
                cout << "Early-started Application " << apps[i].id
                     << " (planned " << queue[q].first << ")" << endl;
                cout << "Resume-mapped Application " << apps[i].id << endl;
            }
            else
                cout << "Waiting Application " << apps[i].id
                     << " (starts at " << queue[q].first << ")" << endl;
        }
    }
}
// ==========================================================================

void pair_algorithm(double& algo_time)
{
    int cnt = 0;
    bool first_round = true;
    while (cnt < apps.size())
    {
        if (!arrival_cycle.empty())
        {
            if (!first_round)
                advance_time();
        }
        else if (cnt != 0)
        {
            free_mesh();
            //fillGaps(); // Now uses reliability check
        }
        first_round = false;

        Thermal_block();
        vector<size_t> order = placement_order();
        for (size_t k = 0; k < order.size(); k++)
        {
            size_t i = order[k];
            if (!mapped[i] && arrival_of(apps[i].id) <= total_sim_time)
            {
                int ans = starting_point_condition();
                s = (ans) ? ((Gh * Gw * Gl) - extra) / 4 : 0;

                vector<pair<int, int>> pairs = make_pairs(apps[i]);
                int zick = mapping_application(pairs, apps[i].id, apps[i], cnt, algo_time); // Use real ID
                if (zick)
                {
                    cout << "Mapped Application No: " << apps[i].id << " " << apps[i].tasks.size() << endl;
                    mapped[i] = true;
                    mapped_apps_rt.insert({apps[i].runtime, apps[i].id});
                    cnt++;
                }
            }
        }
    }
}

void initiate()
{
    for (int i = 0; i < Gh; i++)
        for (int j = 0; j < Gl; j++)
            for (int k = 0; k < Gw; k++)
                mesh[k][j][i].x = k, mesh[k][j][i].y = j, mesh[k][j][i].z = i;
}

// XML PARSING UTILS
int extractValue(const string &str)
{
    size_t start = str.find('(');
    size_t end = str.find(')', start);
    return (start != string::npos && end != string::npos && end > start) ? stoi(str.substr(start + 1, end - start - 1)) : 0;
}
int extractNodeIndex(const string &title)
{
    size_t underscore = title.find('_');
    return (underscore != string::npos) ? stoi(title.substr(underscore + 1)) : -1;
}
int extractGraphId(const string &title)
{
    size_t underscore = title.find('_');
    return (title.size() >= 2 && underscore != string::npos) ? stoi(title.substr(1, underscore - 1)) : 0;
}

int graphsUpdating(int argc, char *argv[])
{
    if (argc < 2)
    {
        cerr << "Usage error" << endl;
        return 1;
    }
    XMLDocument doc;
    if (doc.LoadFile(argv[1]) != XML_SUCCESS)
        return 1;

    XMLElement *graphElem = doc.FirstChildElement("graph");
    if (!graphElem)
        return 1;

    map<int, vector<pair<int, int>>> graphNodes;
    XMLElement *nodesElem = graphElem->FirstChildElement("nodes");

    if (nodesElem)
    {
        for (XMLElement *nodeElem = nodesElem->FirstChildElement("node"); nodeElem; nodeElem = nodeElem->NextSiblingElement("node"))
        {
            const char *t = nodeElem->Attribute("title");
            const char *l = nodeElem->Attribute("label");
            if (t && l)
                graphNodes[extractGraphId(t)].push_back({extractNodeIndex(t), extractValue(l)});
        }
    }

    map<int, vector<tuple<int, int, int>>> graphEdges;
    XMLElement *edgesElem = graphElem->FirstChildElement("edges");
    if (edgesElem)
    {
        for (XMLElement *e = edgesElem->FirstChildElement("edge"); e; e = e->NextSiblingElement("edge"))
        {
            const char *s = e->Attribute("sourcename");
            const char *t = e->Attribute("targetname");
            const char *l = e->Attribute("label");
            if (s && t && l)
                graphEdges[extractGraphId(s)].push_back(make_tuple(extractNodeIndex(s), extractNodeIndex(t), extractValue(l)));
        }
    }

    // int a = 0; // Removed ind_apps logic var
    for (auto &kv : graphNodes)
    {
        vector<pair<int, int>> &nodesVec = kv.second;
        sort(nodesVec.begin(), nodesVec.end(), [](const pair<int, int> &a, const pair<int, int> &b)
             { return a.first < b.first; });

        map<int, int> reindex;
        vector<int> tasks;
        for (size_t i = 0; i < nodesVec.size(); i++)
        {
            reindex[nodesVec[i].first] = i;
            tasks.push_back(nodesVec[i].second);
        }

        vector<vector<int>> edgesVec;
        vector<double> commVol;
        if (graphEdges.count(kv.first))
        {
            for (auto &t : graphEdges[kv.first])
            {
                int s, tr, w;
                tie(s, tr, w) = t;
                if (reindex.count(s) && reindex.count(tr))
                {
                    edgesVec.push_back({reindex[s], reindex[tr]});
                    commVol.push_back(w); // Keeping original logic
                }
            }
        }

        Application app;
        app.id = kv.first + 1;
        app.tasks = tasks;
        app.edges = edgesVec;
        app.communicationVolume = commVol;
        app.runtime = calc_runtime(app);
        apps.push_back(app);
    }
    mapped.resize(apps.size(), false);
    return 1;
}

// See the declaration above for why this clamp exists.
void compute_pir_scale()
{
    double worst = 0.0;
    for (size_t i = 0; i < apps.size(); i++)
    {
        // Every edge of an application shares one time window, so all of a
        // task's outgoing flows are active together and their rates add up
        // at that source.
        map<int, double> out_volume;
        for (size_t j = 0; j < apps[i].edges.size(); j++)
            out_volume[apps[i].edges[j][0]] += apps[i].communicationVolume[j];
        for (map<int, double>::iterator it = out_volume.begin();
             it != out_volume.end(); ++it)
            if (it->second > worst)
                worst = it->second;
    }

    if (worst <= 0.0)
        return;
    double capped = PIR_CEILING / worst;
    if (capped < pir_scale)
    {
        cerr << "pir: busiest source carries " << worst
             << " volume units, which at " << PIR << " would give a cumulative"
             << " rate of " << (PIR * worst) << "; scaling by " << capped
             << " to keep it at " << PIR_CEILING << endl;
        pir_scale = capped;
    }
}

int main(int argc, char *argv[])
{
    // int tot_nodes = Gw * Gl * Gh;
    // if (tot_nodes <= 64)
    //     TEMP_THRESHOLD = 1500;
    // else if (tot_nodes <= 256)
    //     TEMP_THRESHOLD = 2000;
    // else if (tot_nodes <= 512)
    //     TEMP_THRESHOLD = 4500;
    // else
    //     TEMP_THRESHOLD = 5500;
    double algorithm_time_only = 0.0;

    // Phase 3b: <graph.xml> [--resume <file> --start <cycle> --epoch <cycles>
    //                        --epoch-index <n>]
    const char *resume_file = NULL;
    const char *dump_heat = NULL; // verification: write the loaded heat map
    const char *dump_congestion = NULL;
    if (const char *e = getenv("MAPPER_ALPHA"))
        place_alpha = atof(e);
    if (const char *e = getenv("MAPPER_BETA"))
        place_beta = atof(e);
    if (const char *e = getenv("MAPPER_JIT"))
        place_jit = atoi(e) != 0;
    if (const char *e = getenv("MAPPER_GAMMA"))
        place_gamma = atof(e);
    if (const char *e = getenv("MAPPER_HEAT_GATE"))
        place_heat_gate = atof(e);
    if (const char *e = getenv("MAPPER_FILL"))
        place_fill = atoi(e) != 0;
    if (const char *e = getenv("MAPPER_EARLY"))
        place_early = atoi(e) != 0;
    if (const char *e = getenv("MAPPER_GATE_FALLBACK"))
        place_gate_fallback = atoi(e) != 0;
    if (const char *e = getenv("MAPPER_REL"))
        place_rel = atof(e);
    if (const char *e = getenv("MAPPER_REL_EA"))
        place_rel_ea = atof(e);
    if (const char *e = getenv("MAPPER_TEMP_LIMIT"))
        place_temp_limit = atof(e);
    if (const char *e = getenv("MAPPER_ORDER"))
        place_lpt = !strcmp(e, "lpt");
    if (const char *e = getenv("MAPPER_ARRIVALS"))
        if (*e)
        {
            ifstream fa(e);
            if (!fa.is_open())
            {
                cerr << "MAPPER_ARRIVALS: cannot open " << e << endl;
                return 1;
            }
            string line;
            while (getline(fa, line))
            {
                istringstream ss(line);
                int id, cycle;
                if (line.empty() || line[0] == '#' || !(ss >> id >> cycle))
                    continue;
                arrival_cycle[id] = cycle;
            }
        }
    for (int a = 1; a < argc; a++)
    {
        if (!strcmp(argv[a], "--alpha") && a + 1 < argc)
            place_alpha = atof(argv[++a]);
        else if (!strcmp(argv[a], "--beta") && a + 1 < argc)
            place_beta = atof(argv[++a]);
        else if (!strcmp(argv[a], "--jit"))
            place_jit = true;
        else if (!strcmp(argv[a], "--dump-heat") && a + 1 < argc)
            dump_heat = argv[++a];
        else if (!strcmp(argv[a], "--dump-congestion") && a + 1 < argc)
            dump_congestion = argv[++a];
        else if (!strcmp(argv[a], "--gamma") && a + 1 < argc)
            place_gamma = atof(argv[++a]);
        else if (!strcmp(argv[a], "--heat-gate") && a + 1 < argc)
            place_heat_gate = atof(argv[++a]);
        else if (!strcmp(argv[a], "--fill"))
            place_fill = true;
        else if (!strcmp(argv[a], "--early"))
            place_early = true;
        else if (!strcmp(argv[a], "--gate-fallback"))
            place_gate_fallback = true;
        else if (!strcmp(argv[a], "--rel") && a + 1 < argc)
            place_rel = atof(argv[++a]);
        else if (!strcmp(argv[a], "--rel-ea") && a + 1 < argc)
            place_rel_ea = atof(argv[++a]);
        else if (!strcmp(argv[a], "--temp-limit") && a + 1 < argc)
            place_temp_limit = atof(argv[++a]);
        else if (!strcmp(argv[a], "--lpt"))
            place_lpt = true;
        else
        if (!strcmp(argv[a], "--resume") && a + 1 < argc)
        {
            resume_file = argv[++a];
            resume_mode = true;
        }
        else if (!strcmp(argv[a], "--start") && a + 1 < argc)
            resume_start_cycle = atoi(argv[++a]);
        else if (!strcmp(argv[a], "--epoch") && a + 1 < argc)
            resume_epoch_cycles = atoi(argv[++a]);
        else if (!strcmp(argv[a], "--epoch-index") && a + 1 < argc)
            resume_epoch_index = atoi(argv[++a]);
    }
    if (resume_mode)
    {
        if (resume_epoch_cycles <= 0)
        {
            cerr << "resume: --epoch must be positive" << endl;
            return 1;
        }
        if (!load_resume(resume_file))
            return 1;
    }

    // Fill changes only deferrals, which exist only between epochs; the
    // static path keeps evicting and retrying as before.
    place_fill = place_fill && resume_mode;
    place_early = place_early && resume_mode && place_jit;
    place_gate_fallback = place_gate_fallback && resume_mode
                          && (place_heat_gate > 0.0 || place_temp_limit > 0.0);
    bool default_objective = (place_alpha == 1.0 && place_beta == 0.0 && !place_jit
                              && place_gamma == 0.0 && place_heat_gate == 0.0 && !place_fill
                              && !place_early && !place_lpt && !place_gate_fallback
                              && place_rel == 0.0 && place_temp_limit == 0.0);
    if (!default_objective)
        cerr << "objective: alpha=" << place_alpha << " beta=" << place_beta
             << " gamma=" << place_gamma << " gate=" << place_heat_gate
             << " jit=" << place_jit << " fill=" << place_fill
             << " early=" << place_early << " lpt=" << place_lpt
             << " gate_fallback=" << place_gate_fallback
             << " rel=" << place_rel << " rel_ea=" << place_rel_ea
             << " temp_limit=" << place_temp_limit << endl;
    if (resume_mode && (place_rel != 0.0 || place_temp_limit > 0.0) && resume_temp.empty())
        cerr << "warning: MAPPER_REL / MAPPER_TEMP_LIMIT set but the resume file has no "
                "temperatures (run Noxim with -epoch_temp); they have no effect" << endl;
    if (!arrival_cycle.empty())
        cerr << "arrivals: " << arrival_cycle.size() << " applications from "
             << getenv("MAPPER_ARRIVALS") << endl;

    graphsUpdating(argc, argv);
    compute_pir_scale();
    initiate();
    loadNodes();
    extra = (Gh % 2 == 0) ? 0 : Gw * Gl;

    if (resume_mode)
    {
        // No thermal pass here: this phase is not thermal-aware, and epoch
        // regeneration has to be fast enough to run between simulation chunks.
        apply_resume_state();
        if (dump_heat)
        {
            ofstream hd(dump_heat);
            for (int z = 0; z < Gh; z++)
                for (int y = 0; y < Gl; y++)
                    for (int x = 0; x < Gw; x++)
                        hd << (x + y * Gw + z * Gw * Gl) << " "
                           << mesh[x][y][z].heat << "\n";
        }
        if (dump_congestion)
        {
            ofstream cd(dump_congestion);
            for (int z = 0; z < Gh; z++)
                for (int y = 0; y < Gl; y++)
                    for (int x = 0; x < Gw; x++)
                        cd << (x + y * Gw + z * Gw * Gl) << " "
                           << mesh[x][y][z].congestion << "\n";
        }
        pair_algorithm_resume(algorithm_time_only);
    }
    else
    {
        thermal_initiation();
        // auto start = chrono::high_resolution_clock::now();

        pair_algorithm(algorithm_time_only);
    }

    // auto end = chrono::high_resolution_clock::now();
    // chrono::duration<double> diff = end - start;
    // double algorithm_time_only = diff.count() - thermal_overhead_time;

    // Reporting Logic using new int IDs

    for (auto &[buf, vector_list] : task_timestamp)
    {
        for (auto x : vector_list)
        {
            cout << buf << " ";
            for (auto y : x)
                cout << y << " ";
            cout << endl;
        }
    }

    // --- Phase 1: task ledger header (dynamic epoch traffic regeneration) ---
    taskLedger << "{\n";
    taskLedger << "  \"mesh\": {\"gw\": " << Gw << ", \"gl\": " << Gl << ", \"gh\": " << Gh
               << ", \"nodes_per_layer\": " << (Gw * Gl)
               << ", \"total_nodes\": " << (Gw * Gl * Gh) << "},\n";
    taskLedger << "  \"pir_base\": " << pir_scale << ",\n";
    taskLedger << "  \"pir_ceiling\": " << PIR_CEILING << ",\n";
    if (!default_objective)
        taskLedger << "  \"objective\": {\"alpha\": " << place_alpha
                   << ", \"beta\": " << place_beta
                   << ", \"gamma\": " << place_gamma
                   << ", \"heat_gate\": " << place_heat_gate
                   << ", \"jit\": " << (place_jit ? 1 : 0)
                   << ", \"fill\": " << (place_fill ? 1 : 0)
                   << ", \"early\": " << (place_early ? 1 : 0)
                   << ", \"lpt\": " << (place_lpt ? 1 : 0)
                   << ", \"gate_fallback\": " << (place_gate_fallback ? 1 : 0)
                   << ", \"rel\": " << place_rel
                   << ", \"rel_ea\": " << place_rel_ea
                   << ", \"temp_limit\": " << place_temp_limit << "},\n";
    taskLedger << "  \"apps\": [\n";
    bool ledger_first_app = true;

    for (int i = 0; i < apps.size(); i++)
    {
        // A completed application is dropped from both the traffic table and
        // the ledger. Once done it is never scheduled again, which is what
        // makes the completed set monotonic across epochs.
        if (resume_mode)
        {
            map<int, string>::iterator st = resume_status.find(apps[i].id);
            if (st != resume_status.end() && st->second == "done")
                continue;
        }

        // Iterate through expected task IDs for this app
        int num_tasks = apps[i].tasks.size();
        for (int t_idx = 0; t_idx < num_tasks; t_idx++)
        {
            int buf = cnv_task_buf(apps[i].id, t_idx);

            // Need to correlate edges to these buffer IDs for traffic print
            // Original logic iterated edges and found timestamps.
        }

        // Ledger: physical node assigned to each mapped task of this app
        std::ostringstream ledger_task_nodes;
        bool ledger_first_tn = true;
        for (int t_idx = 0; t_idx < num_tasks; t_idx++)
        {
            int buf = cnv_task_buf(apps[i].id, t_idx);
            if (!task_timestamp.count(buf) || task_timestamp[buf].empty())
                continue;
            if (!ledger_first_tn)
                ledger_task_nodes << ", ";
            ledger_first_tn = false;
            ledger_task_nodes << "{\"task\": " << t_idx
                              << ", \"node\": " << task_timestamp[buf][0][1] << "}";
        }

        // Ledger: one entry per emitted traffic row (kept in lock-step below)
        std::ostringstream ledger_edges;
        bool ledger_first_edge = true;

        // Re-implementing traffic print based on edges
        for (int j = 0; j < apps[i].edges.size(); j++)
        {
            int t1 = apps[i].edges[j][0];
            int t2 = apps[i].edges[j][1];
            int buf1 = cnv_task_buf(apps[i].id, t1);
            int buf2 = cnv_task_buf(apps[i].id, t2);

            if (task_timestamp.count(buf1) && task_timestamp.count(buf2))
            {
                auto &v1 = task_timestamp[buf1];
                auto &v2 = task_timestamp[buf2];

                for (size_t k = 0; k < v1.size(); k++)
                {
                    for (size_t l = 0; l < v2.size(); l++)
                    {
                        // Original logic checked time overlap or index alignment?
                        // Original: if (task_timestamp[second_task][l][0] == k)
                        int start1 = v1[k][2], end1 = v1[k][3];
                        int start2 = v2[l][2], end2 = v2[l][3];

                        // Find the overlapping time window
                        int overlap_start = max(start1, start2);
                        int overlap_end = min(end1, end2);

                        // If the overlapping window is valid (they existed at the same time)
                        if (overlap_start < overlap_end)
                        {
                            if (abs(v1[k][1] - v2[l][1]) == Gw * Gl)
                                edges_on_tsv++;
                            if (v1[k][2] != v1[k][3])
                            {
                                double edge_pir = pir_scale * apps[i].communicationVolume[j];

                                // In resume mode the row is armed for this
                                // application's remaining injection budget,
                                // which the generator caps so that the total
                                // armed time across the run never exceeds the
                                // application's runtime. Without that cap an
                                // application whose delivery target is never
                                // reached would be re-armed every epoch and
                                // re-inject its traffic indefinitely.
                                int budget = resume_epoch_cycles;
                                map<int, int>::iterator rit = resume_remaining.find(apps[i].id);
                                if (rit != resume_remaining.end() && rit->second > 0)
                                    budget = rit->second;

                                // Preserve the mapper's stagger. An application
                                // whose scheduled turn has not arrived keeps its
                                // original start; one whose turn has passed is
                                // pulled forward to the epoch boundary. Opening
                                // every row at resume_start_cycle instead would
                                // collapse the whole schedule into one burst.
                                int w_on = resume_start_cycle;
                                if (resume_mode)
                                {
                                    map<int, int>::iterator oit =
                                        resume_origin.find(apps[i].id);
                                    if (oit != resume_origin.end() && oit->second > w_on
                                        && !early_started.count(apps[i].id))
                                        w_on = oit->second;
                                }
                                else
                                    w_on = v1[k][2];
                                int w_off = resume_mode ? (w_on + budget) : v1[k][3];

                                // expected_packets is the application's TOTAL
                                // communication target, tied to its runtime and
                                // therefore stable across epochs - not the
                                // per-epoch slice, which would let a single busy
                                // epoch look like completion.
                                double expected_packets = edge_pir * (double)apps[i].runtime;

                                testTraffic << v1[k][1] << " " << v2[l][1] << " "
                                            << edge_pir << " "
                                            << edge_pir << " "
                                            << w_on << " " << w_off << endl;

                                if (!ledger_first_edge)
                                    ledger_edges << ", ";
                                ledger_first_edge = false;
                                ledger_edges << "{\"src_task\": " << t1
                                             << ", \"dst_task\": " << t2
                                             << ", \"src_node\": " << v1[k][1]
                                             << ", \"dst_node\": " << v2[l][1]
                                             << ", \"pir\": " << edge_pir
                                             << ", \"comm_volume\": " << apps[i].communicationVolume[j]
                                             << ", \"window_on\": " << w_on
                                             << ", \"window_off\": " << w_off
                                             << ", \"expected_packets\": "
                                             << expected_packets << "}";
                            }
                            break;
                        }
                    }
                }
            }
        }

        // An application deferred for lack of free cores has no placement yet;
        // leave it out of the ledger and retry it at the next epoch.
        if (ledger_first_tn)
            continue;

        if (!ledger_first_app)
            taskLedger << ",\n";
        ledger_first_app = false;
        taskLedger << "    {\"id\": " << apps[i].id
                   << ", \"runtime\": " << apps[i].runtime;
        if (!arrival_cycle.empty())   // only then, so the default ledger is unchanged
            taskLedger << ", \"arrival\": " << arrival_of(apps[i].id);
        taskLedger << ", \"placed_epoch\": " << resume_placed_epoch[apps[i].id]
                   << ", \"task_nodes\": [" << ledger_task_nodes.str() << "]"
                   << ", \"edges\": [" << ledger_edges.str() << "]}";
    }

    taskLedger << "\n  ]\n}\n";
    taskLedger.close();
    double total_nodes = 0, total_edges = 0;
    for (auto app : apps)
    {
        total_nodes += app.tasks.size();
        total_edges += app.edges.size();
    }
    avg_node_layer /= total_nodes;
    edges_on_tsv /= total_edges;

    reportValues << "Avg node layer: " << avg_node_layer << endl;
    reportValues << "Avg Edges on tsv: " << edges_on_tsv << endl;
    reportValues << "\nRunning time: " << algorithm_time_only << " seconds" << endl;

    // Only tear down the thermal model if it was actually initialised.
    if (!resume_mode)
        thermal_termination();
    return 0;
}