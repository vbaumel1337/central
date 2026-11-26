--!strict
-- Builds the latency-measurement rig and turns the samples clients report into each player's
-- latency attribute. See central/README.md, "How Character Latency Is Measured".
--
-- The rig is two identical rotors: parts swung around one anchored pivot by motorised hinges.
-- On the server they share the same angle at all times. Each client predicts one and not the
-- other, so the angle between them is how far behind its replicated view runs (CentralClient).
-- The motion is physics-driven, as prediction needs, but has no controller state and a fixed
-- radius, so the predicted rotor doesn't mispredict the way a walking humanoid did.
local Players = game:GetService("Players")
local RunService = game:GetService("RunService")
local Settings = require(script.Parent.Parent.Settings)

local CharacterLatency = {}

local hasStarted = false

local function makeRotor(pivot: BasePart, name: string, radius: number, speed: number): HingeConstraint
	local rotor = Instance.new("Part")
	rotor.Name = name
	rotor.Size = Vector3.new(2, 2, 2)
	rotor.CanCollide = false
	rotor.CanQuery = false
	rotor.CanTouch = false
	rotor.CFrame = pivot.CFrame * CFrame.new(radius, 0, 0)

	-- the hinge turns about each attachment's primary axis; both point straight up
	local pivotAttachment = Instance.new("Attachment")
	pivotAttachment.Name = name .. "Attachment"
	pivotAttachment.Axis = Vector3.yAxis
	pivotAttachment.SecondaryAxis = Vector3.xAxis
	pivotAttachment.Parent = pivot

	local rotorAttachment = Instance.new("Attachment")
	rotorAttachment.Position = Vector3.new(-radius, 0, 0)
	rotorAttachment.Axis = Vector3.yAxis
	rotorAttachment.SecondaryAxis = Vector3.xAxis
	rotorAttachment.Parent = rotor

	local hinge = Instance.new("HingeConstraint")
	hinge.Name = "Hinge"
	hinge.Attachment0 = pivotAttachment
	hinge.Attachment1 = rotorAttachment
	hinge.ActuatorType = Enum.ActuatorType.Motor
	hinge.AngularVelocity = speed
	hinge.MotorMaxTorque = math.huge
	hinge.MotorMaxAcceleration = math.huge
	hinge.Parent = rotor

	rotor.Parent = pivot.Parent
	return hinge
end

function CharacterLatency.Start()
	if not RunService:IsServer() then
		warn("CharacterLatency.Start can only be called on the server")
		return
	end

	if hasStarted then
		warn("CharacterLatency.Start can only be called once")
		return
	end
	hasStarted = true

	local Folder = script:WaitForChild("CharacterLatency")
	local Remote = Folder:WaitForChild("CharacterLatencyRemote") :: RemoteEvent

	local LATENCY_ATTRIBUTE = Settings.LATENCY_ATTRIBUTE
	local LATENCY_OFFSET = Settings.LATENCY_OFFSET
	local MAX_LATENCY = Settings.MAX_LATENCY
	local LATENCY_CEILING = Settings.LATENCY_CEILING
	local LATENCY_SAMPLE_WINDOW = Settings.LATENCY_SAMPLE_WINDOW
	local ROTOR_SPEED = Settings.LATENCY_ROTOR_SPEED

	-- MAX_LATENCY is the authored, security-relevant knob (see README); LATENCY_CEILING is what
	-- the history ring can actually service. MAX_LATENCY can only ever lower the effective value,
	-- never raise it past what the ring supports.
	local EFFECTIVE_MAX_LATENCY = math.min(MAX_LATENCY, LATENCY_CEILING)
	if MAX_LATENCY > LATENCY_CEILING then
		warn(string.format(
			"Central: Settings.MAX_LATENCY (%.3fs) exceeds LATENCY_CEILING (%.3fs); rewind is capped at %.3fs. "
				.. "Lower MAX_LATENCY, or raise FRAME_CAP, to silence this.",
			MAX_LATENCY, LATENCY_CEILING, EFFECTIVE_MAX_LATENCY
		))
	end

	-- The client reads the gap between the rotors as an angle in (-180, 180] degrees, so a delay
	-- that turns them half a revolution apart or more reads as a smaller one.
	local largestReadableLatency = math.pi / ROTOR_SPEED
	if EFFECTIVE_MAX_LATENCY >= largestReadableLatency then
		warn(string.format(
			"Central: Settings.LATENCY_ROTOR_SPEED (%.2f rad/s) only reads latencies below %.3fs, less than the "
				.. "%.3fs rewind limit. Lower LATENCY_ROTOR_SPEED below %.2f rad/s.",
			ROTOR_SPEED, largestReadableLatency, EFFECTIVE_MAX_LATENCY, math.pi / EFFECTIVE_MAX_LATENCY
		))
	end

	local pivot = Instance.new("Part")
	pivot.Name = "Pivot"
	pivot.Size = Vector3.new(1, 1, 1)
	pivot.Anchored = true
	pivot.CanCollide = false
	pivot.CanQuery = false
	pivot.CanTouch = false
	pivot.CFrame = CFrame.new(Settings.LATENCY_RIG_POSITION)
	pivot.Parent = Folder

	-- created together at the same angle, so they turn in step from the first frame
	makeRotor(pivot, "LatencyRotorPredicted", Settings.LATENCY_ROTOR_RADIUS, ROTOR_SPEED)
	makeRotor(pivot, "LatencyRotorDelayed", Settings.LATENCY_ROTOR_RADIUS, ROTOR_SPEED)

	Folder.Parent = workspace

	local latencySamples = {} :: {[Player]: {number}}

	Players.PlayerRemoving:Connect(function(player)
		latencySamples[player] = nil
	end)

	Remote.OnServerEvent:Connect(function(player: Player, latency: number)
		--NaN is dropped rather than clamped: math.clamp propagates it, and a single NaN
		--sample would poison the averaged attribute and disable rewinding for this player
		if typeof(latency) ~= "number" or latency ~= latency then
			return
		end

		local sample = math.clamp(latency + LATENCY_OFFSET, 0, EFFECTIVE_MAX_LATENCY)

		local samples = latencySamples[player]
		if not samples then
			samples = {}
			latencySamples[player] = samples
		end

		table.insert(samples, sample)
		if #samples > LATENCY_SAMPLE_WINDOW then
			table.remove(samples, 1)
		end

		local sum = 0
		for _, value in samples do
			sum += value
		end

		player:SetAttribute(LATENCY_ATTRIBUTE, sum / #samples)
	end)
end

return CharacterLatency
