--!strict
local RunService = game:GetService("RunService")
local Players = game:GetService("Players")

local isClient = RunService:IsClient()
local isServer = RunService:IsServer()

local CentralServer : typeof(require(script.CentralServer))
if isServer then
    CentralServer = require(script.CentralServer)
end

local CentralClient : typeof(require(script.CentralClient))
if isClient then
    CentralClient = require(script.CentralClient)
end

local bolt = require(script.bolt)
local visualizer = require(script.visualizer)
local Settings = require(script.Settings)

local RAYCAST_MARGIN = Settings.RAYCAST_MARGIN

local DEBUG_MODE = Settings.DEBUG_MODE
local DEBUG_LIFETIME = Settings.DEBUG_LIFETIME
local DEBUG_RAY_COLOR = Color3.new(0, 0, 1)
local DEBUG_HIT_COLOR = Color3.new(0, 1, 0)
local DEBUG_PREDICTED_HITBOX_COLOR = Color3.new(1, 1, 0)

export type QueryConfiguration = {
    frameRange:number?,
    check:((part:BasePart)->(boolean))?
}


local Central =  {Settings = Settings}

local hasStarted = false

function Central.Start()
    if hasStarted then
        warn("Central.Start can only be called once")
        return
    end
    hasStarted = true

    if isServer then
        CentralServer.Start()
    end

    if isClient then
        task.spawn(function()
            CentralClient.Start()
        end)
    end
end

function Central.AddCollisionGroup(name: string)
    if not isServer then
        warn("Central.AddCollisionGroup can only be called on the server")
        return
    end
    CentralServer.AddCollisionGroup(name)
end

function Central.RemoveCollisionGroup(name: string)
    if not isServer then
        warn("Central.RemoveCollisionGroup can only be called on the server")
        return
    end
    CentralServer.RemoveCollisionGroup(name)
end

function Central.AddQueryGroup(name: string)
    if not isServer then
        warn("Central.AddQueryGroup can only be called on the server")
        return
    end
    CentralServer.AddQueryGroup(name)
end

function Central.RemoveQueryGroup(name: string)
    if not isServer then
        warn("Central.RemoveQueryGroup can only be called on the server")
        return
    end
    CentralServer.RemoveQueryGroup(name)
end

local debugDraws: {{draw: () -> (), expireTime: number}} = {}

local function pushDebugDraw(draw: () -> ())
    table.insert(debugDraws, {draw = draw, expireTime = os.clock() + DEBUG_LIFETIME})
end

local hitboxViews: {[Player]: {[string]: boolean}} = {}
local hitboxViewsAll: {[Player]: boolean} = {}
local SERVER_OWNER_NAME = "Server" -- matches PartRegister's default owner for unattributed hitboxes

local function drawPredictedHitboxes(player: Player, ownerName: string)
    local hitboxes = CentralServer.GetPredictedHitboxes(player, ownerName)
    visualizer.next_color(DEBUG_PREDICTED_HITBOX_COLOR)
    for _, hitbox in hitboxes do
        visualizer.components.box(hitbox.cframe, hitbox.shape)
    end
end

if DEBUG_MODE then
    RunService.PostSimulation:Connect(function()
        local now = os.clock()
        for i = #debugDraws, 1, -1 do
            local entry = debugDraws[i]
            if now > entry.expireTime then
                table.remove(debugDraws, i)
                continue
            end
            entry.draw()
        end

        if isServer then
            for player, owners in hitboxViews do
                for ownerName in owners do
                    drawPredictedHitboxes(player, ownerName)
                end
            end

            for player in hitboxViewsAll do
                for _, otherPlayer in Players:GetPlayers() do
                    if otherPlayer == player then
                        continue
                    end
                    drawPredictedHitboxes(player, otherPlayer.Name)
                end
                drawPredictedHitboxes(player, SERVER_OWNER_NAME)
            end
        end
    end)

    if isServer then
        Players.PlayerRemoving:Connect(function(player)
            hitboxViews[player] = nil
            hitboxViewsAll[player] = nil
        end)
    end
end

function Central.ShowHitboxes(player: Player, owner: string)
    if not DEBUG_MODE then
        return
    end
    if not isServer then
        warn("Central.ShowHitboxes can only be called on the server")
        return
    end

    local owners = hitboxViews[player]
    if not owners then
        owners = {}
        hitboxViews[player] = owners
    end
    owners[owner] = true
end

function Central.HideHitboxes(player: Player, owner: string)
    if not DEBUG_MODE then
        return
    end
    if not isServer then
        warn("Central.HideHitboxes can only be called on the server")
        return
    end

    local owners = hitboxViews[player]
    if not owners then
        return
    end
    owners[owner] = nil
    if next(owners) == nil then
        hitboxViews[player] = nil
    end
end

function Central.ShowAllPlayerHitboxes(player: Player)
    if not DEBUG_MODE then
        return
    end
    if not isServer then
        warn("Central.ShowAllPlayerHitboxes can only be called on the server")
        return
    end

    hitboxViewsAll[player] = true
end

function Central.RemoveAllPlayerHitboxes(player: Player)
    if not DEBUG_MODE then
        return
    end
    if not isServer then
        warn("Central.RemoveAllPlayerHitboxes can only be called on the server")
        return
    end

    hitboxViewsAll[player] = nil
end

local function mergeSetUnique(result: {BasePart}, extra: {[BasePart]: any})
    local seen: {[BasePart]: boolean} = {}
    for _, part in result do
        seen[part] = true
    end
    for part in extra do
        if not seen[part] then
            seen[part] = true
            table.insert(result, part)
        end
    end
end

-- Each part's CFrame as an overlap query saw it: a part the historical pass matched gets the
-- CFrame of the frame it matched in (where the player saw it), any other its current CFrame.
local function seenCFrames(result: {BasePart}, historical: {[BasePart]: any}?): {[BasePart]: CFrame}
    local cframes: {[BasePart]: CFrame} = {}
    if historical then
        for part, hitbox in historical do
            cframes[part] = hitbox.cframe
        end
    end
    for _, part in result do
        if not cframes[part] then
            cframes[part] = part.CFrame
        end
    end
    return cframes
end

local function raycastExcludeRetry(origin: Vector3, direction: Vector3, params: RaycastParams, check: (BasePart) -> boolean): (RaycastResult?, number?)
    local unit = direction.Unit
    local remainingLength = direction.Magnitude
    local currentOrigin = origin
    local traveledTotal = 0

    local exclude: {Instance} = if params.ExcludeInstances then table.clone(params.ExcludeInstances) else {}

    while remainingLength > RAYCAST_MARGIN do
        params.ExcludeInstances = exclude
        local result = workspace:Raycast(currentOrigin, unit * remainingLength, params)
        if not result then
            return nil, nil
        end
        if check(result.Instance) then
            return result, traveledTotal + result.Distance
        end

        table.insert(exclude, result.Instance)

        local step = result.Distance + RAYCAST_MARGIN
        currentOrigin += unit * step
        remainingLength -= step
        traveledTotal += step
    end

    return nil, nil
end

local function shapecastExcludeRetry(part: Part, direction: Vector3, params: RaycastParams, check: (BasePart) -> boolean): RaycastResult?
    local exclude: {Instance} = if params.ExcludeInstances then table.clone(params.ExcludeInstances) else {}

    while true do
        params.ExcludeInstances = exclude
        local result = workspace:Shapecast(part, direction, params)
        if not result then
            return nil
        end
        if check(result.Instance) then
            return result
        end

        table.insert(exclude, result.Instance)
    end
end

-- The live pass covers the world only. Hitbox parts sit in collision groups the query groups never
-- collide with, so these casts pass through them; every hitbox, the querying player's own included,
-- is answered by the historical pass (CentralServer.QueryPlayer*).
local function liveWorldRaycast(origin: Vector3, direction: Vector3, params: RaycastParams?, check: ((BasePart) -> boolean)?): (RaycastResult?, number?)
    local blanket = RaycastParams.new()
    if params then
        if params.ExcludeInstances then
            blanket.ExcludeInstances = params.ExcludeInstances
        end
        if params.IncludeInstances then
            blanket.IncludeInstances = params.IncludeInstances
        end
        if params.RespectCanCollide ~= nil then
            blanket.RespectCanCollide = params.RespectCanCollide
        end
    end
    if params and params.CollisionGroup and CentralServer.IsQueryGroup(params.CollisionGroup) then
        blanket.CollisionGroup = params.CollisionGroup
    else
        blanket.CollisionGroup = Settings.DEFAULT_HITBOX_QUERY_GROUP
    end

    local result: RaycastResult?
    local resultDistance: number?
    if check then
        result, resultDistance = raycastExcludeRetry(origin, direction, blanket, check)
    else
        result = workspace:Raycast(origin, direction, blanket)
    end

    return result, resultDistance
end

local function liveWorldOverlap(queryFn: (OverlapParams?) -> {BasePart}, params: OverlapParams?, check: ((BasePart) -> boolean)?): {BasePart}
    local blanket = OverlapParams.new()
    if params then
        if params.ExcludeInstances then
            blanket.ExcludeInstances = params.ExcludeInstances
        end
        if params.IncludeInstances then
            blanket.IncludeInstances = params.IncludeInstances
        end
        if params.RespectCanCollide ~= nil then
            blanket.RespectCanCollide = params.RespectCanCollide
        end
        if params.MaxParts then
            blanket.MaxParts = params.MaxParts
        end
    end
    if params and params.CollisionGroup and CentralServer.IsQueryGroup(params.CollisionGroup) then
        blanket.CollisionGroup = params.CollisionGroup
    else
        blanket.CollisionGroup = Settings.DEFAULT_HITBOX_QUERY_GROUP
    end
    local result = queryFn(blanket)

    if check then
        for i = #result, 1, -1 do
            if not check(result[i]) then
                table.remove(result, i)
            end
        end
    end

    return result
end

local function liveWorldShapecast(part: Part, direction: Vector3, params: RaycastParams?, check: ((BasePart) -> boolean)?): RaycastResult?
    local blanket = RaycastParams.new()
    if params then
        if params.ExcludeInstances then
            blanket.ExcludeInstances = params.ExcludeInstances
        end
        if params.IncludeInstances then
            blanket.IncludeInstances = params.IncludeInstances
        end
        if params.RespectCanCollide ~= nil then
            blanket.RespectCanCollide = params.RespectCanCollide
        end
    end
    if params and params.CollisionGroup and CentralServer.IsQueryGroup(params.CollisionGroup) then
        blanket.CollisionGroup = params.CollisionGroup
    else
        blanket.CollisionGroup = Settings.DEFAULT_HITBOX_QUERY_GROUP
    end

    local result: RaycastResult?
    if check then
        result = shapecastExcludeRetry(part, direction, blanket, check)
    else
        result = workspace:Shapecast(part, direction, blanket)
    end

    return result
end

function Central.Raycast(player:Player, origin:Vector3, direction:Vector3, raycastParams:RaycastParams?, querySettings: QueryConfiguration?) : (number?,BasePart?, Vector3?, Vector3?)
    local distance:number?, instance:BasePart?, position:Vector3?, normal:Vector3?
    local check = querySettings and querySettings.check

    if isServer then
        local raycastResult, raycastDistanceOverride = liveWorldRaycast(origin, direction, raycastParams, check)
        if raycastResult then
            distance = raycastDistanceOverride or raycastResult.Distance
            instance = raycastResult.Instance
            position = raycastResult.Position
            normal = raycastResult.Normal
        end
    else
        local raycastResult = workspace:Raycast(origin, direction, raycastParams)
        if raycastResult then
            distance = raycastResult.Distance
            instance = raycastResult.Instance
            position = raycastResult.Position
            normal = raycastResult.Normal
        end
    end

    if isServer then
        local newDirection = if distance then direction.Unit*(distance+RAYCAST_MARGIN)  else direction

        local hitbox, hitPoint, hitDistance, hitNormal = CentralServer.QueryPlayerRaycast(player, origin, newDirection, querySettings and querySettings.frameRange, raycastParams, check)
        if hitbox and (not distance or (hitDistance :: number) < distance) then
            distance = hitDistance
            instance = hitbox.instance
            position = hitPoint
            normal = hitNormal
        end
    end

    if DEBUG_MODE then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.ray(origin, origin + direction)

            if instance then
                visualizer.next_color(DEBUG_HIT_COLOR)
                visualizer.components.box(instance.CFrame, bolt.create_box(instance.Size))
            end
        end)
    end

    return distance, instance, position, normal
end

function Central.Shapecast(player:Player, part:Part, direction:Vector3, raycastParams:RaycastParams?, querySettings: QueryConfiguration?) : (number?, BasePart?, Vector3?, Vector3?)
    local distance:number?, instance:BasePart?, position:Vector3?, normal:Vector3?
    local check = querySettings and querySettings.check

    local castResult = if isServer
        then liveWorldShapecast(part, direction, raycastParams, check)
        else workspace:Shapecast(part, direction, raycastParams)
    if castResult then
        distance = castResult.Distance
        instance = castResult.Instance
        position = castResult.Position
        normal = castResult.Normal
    end

    if isServer then
        local newDirection = if distance then direction.Unit*(distance+RAYCAST_MARGIN) else direction

        local hitbox, hitPoint, hitDistance, hitNormal = CentralServer.QueryPlayerShapecast(player, part.CFrame, bolt.create_from_part(part), newDirection, querySettings and querySettings.frameRange, raycastParams, check)
        if hitbox and (not distance or (hitDistance :: number) < distance) then
            distance = hitDistance
            instance = hitbox.instance
            position = hitPoint
            normal = hitNormal
        end
    end

    if DEBUG_MODE then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.box(part.CFrame, bolt.create_box(part.Size))
            visualizer.components.ray(part.Position, part.Position + direction)

            if instance then
                visualizer.next_color(DEBUG_HIT_COLOR)
                visualizer.components.box(instance.CFrame, bolt.create_box(instance.Size))
            end
        end)
    end

    return distance, instance, position, normal
end

function Central.SimpleShapecast(player:Player, part:Part, direction:Vector3, raycastParams:RaycastParams?, querySettings: QueryConfiguration?) : (number?, BasePart?)
    local distance:number?, instance:BasePart?
    local check = querySettings and querySettings.check

    local castResult = if isServer
        then liveWorldShapecast(part, direction, raycastParams, check)
        else workspace:Shapecast(part, direction, raycastParams)
    if castResult then
        distance = castResult.Distance
        instance = castResult.Instance
    end

    if isServer then
        local newDirection = if distance then direction.Unit*(distance+RAYCAST_MARGIN) else direction

        local hitbox, hitDistance = CentralServer.QueryPlayerSimpleShapecast(player, part.CFrame, bolt.create_from_part(part), newDirection, querySettings and querySettings.frameRange, raycastParams, check)
        if hitbox and (not distance or (hitDistance :: number) < distance) then
            distance = hitDistance
            instance = hitbox.instance
        end
    end

    if DEBUG_MODE then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.box(part.CFrame, bolt.create_box(part.Size))
            visualizer.components.ray(part.Position, part.Position + direction)

            if instance then
                visualizer.next_color(DEBUG_HIT_COLOR)
                visualizer.components.box(instance.CFrame, bolt.create_box(instance.Size))
            end
        end)
    end

    return distance, instance
end

-- Overlap queries (GetBoundsInRadius, GetPartBoundsInBox, GetPartsInPart) also return each
-- part's CFrame as the query saw it: on the server, a part matched in the player's past frames
-- gets that frame's CFrame (where the player saw it), any other part its current one; on the
-- client, every part its current CFrame.
function Central.GetBoundsInRadius(player:Player, position:Vector3, radius:number, overlapParams:OverlapParams?, querySettings: QueryConfiguration?) : ({BasePart}, {[BasePart]: CFrame})
    local result = if isServer
        then liveWorldOverlap(function(p) return workspace:GetPartBoundsInRadius(position, radius, p) end, overlapParams, querySettings and querySettings.check)
        else workspace:GetPartBoundsInRadius(position, radius, overlapParams)

    local serverResult = nil
    if isServer then
        serverResult = CentralServer.QueryPlayerShape(player, CFrame.new(position), bolt.create_sphere(radius), querySettings and querySettings.frameRange, overlapParams, querySettings and querySettings.check)
        mergeSetUnique(result, serverResult)
    end
    local cframes = seenCFrames(result, serverResult)

    if DEBUG_MODE and #result > 0 then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.sphere(position, bolt.create_sphere(radius))

            visualizer.next_color(DEBUG_HIT_COLOR)
            for _, part in result do
                visualizer.components.box(cframes[part], bolt.create_box(part.Size))
            end
        end)
    end

    return result, cframes
end

function Central.GetPartBoundsInBox(player:Player, cframe:CFrame, size:Vector3, overlapParams:OverlapParams?, querySettings: QueryConfiguration?) : ({BasePart}, {[BasePart]: CFrame})
    local result = if isServer
        then liveWorldOverlap(function(p) return workspace:GetPartBoundsInBox(cframe, size, p) end, overlapParams, querySettings and querySettings.check)
        else workspace:GetPartBoundsInBox(cframe, size, overlapParams);


    local serverResult = nil
    if isServer then
        serverResult = CentralServer.QueryPlayerShape(player, cframe, bolt.create_box(size), querySettings and querySettings.frameRange, overlapParams, querySettings and querySettings.check)
        mergeSetUnique(result, serverResult)
    end
    local cframes = seenCFrames(result, serverResult)

    if DEBUG_MODE and #result > 0 then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.box(cframe, bolt.create_box(size))

            visualizer.next_color(DEBUG_HIT_COLOR)
            for _, part in result do
                visualizer.components.box(cframes[part], bolt.create_box(part.Size))
            end
        end)
    end

    return result, cframes
end

function Central.GetPartsInPart(player:Player, part:Part, overlapParams:OverlapParams?, querySettings: QueryConfiguration?) : ({BasePart}, {[BasePart]: CFrame})
    local result = if isServer
        then liveWorldOverlap(function(p) return workspace:GetPartsInPart(part, p) end, overlapParams, querySettings and querySettings.check)
        else workspace:GetPartsInPart(part, overlapParams)

    local serverResult = nil
    if isServer then
        serverResult = CentralServer.QueryPlayerShape(player, part.CFrame, bolt.create_from_part(part), querySettings and querySettings.frameRange, overlapParams, querySettings and querySettings.check)
        mergeSetUnique(result, serverResult)
    end
    local cframes = seenCFrames(result, serverResult)

    if DEBUG_MODE and #result > 0 then
        pushDebugDraw(function()
            visualizer.next_color(DEBUG_RAY_COLOR)
            visualizer.components.box(part.CFrame, bolt.create_box(part.Size))

            visualizer.next_color(DEBUG_HIT_COLOR)
            for _, otherPart in result do
                visualizer.components.box(cframes[otherPart], bolt.create_box(otherPart.Size))
            end
        end)
    end

    return result, cframes
end

return Central
