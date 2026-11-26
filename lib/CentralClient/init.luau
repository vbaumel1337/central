--!strict
-- Measures how far behind this client's replicated view runs and reports it to the server.
-- See central/README.md, "How Character Latency Is Measured".
local RunService = game:GetService("RunService")

local Settings = require(script.Parent.Settings)

local CentralClient = {}

local hasStarted = false

-- Wraps an angle in degrees into (-180, 180].
local function normalizeDegrees(angle: number): number
	angle = angle % 360
	if angle > 180 then
		angle -= 360
	end
	return angle
end

function CentralClient.Start()
	if not RunService:IsClient() then
		warn("CentralClient.Start can only be called on the client")
		return
	end

	if hasStarted then
		warn("CentralClient.Start can only be called once")
		return
	end
	hasStarted = true

	local Folder = workspace:FindFirstChild("CharacterLatency")
	while not Folder do
		task.wait()
		Folder = workspace:FindFirstChild("CharacterLatency")
	end
	local Remote = Folder:WaitForChild("CharacterLatencyRemote") :: RemoteEvent

	local predicted = Folder:WaitForChild("LatencyRotorPredicted") :: BasePart
	local delayed = Folder:WaitForChild("LatencyRotorDelayed") :: BasePart
	local predictedHinge = predicted:WaitForChild("Hinge") :: HingeConstraint
	local delayedHinge = delayed:WaitForChild("Hinge") :: HingeConstraint

	-- The predicted rotor is simulated ahead, at this client's present; the other is shown from
	-- the server's state, as far in the past as every other replicated part. On the server they
	-- always share an angle, so the angle between them here, over the rotor speed, is that delay.
	RunService:SetPredictionMode(predicted, Enum.PredictionMode.On)
	RunService:SetPredictionMode(delayed, Enum.PredictionMode.Off)

	local SPEED_DEGREES = math.deg(Settings.LATENCY_ROTOR_SPEED)
	local REPORT_INTERVAL = Settings.LATENCY_REPORT_INTERVAL

	local sum = 0
	local count = 0
	local nextReport = time() + REPORT_INTERVAL

	RunService.PostSimulation:Connect(function()
		-- mid-resimulation the predicted rotor is somewhere in the past
		if RunService:IsResimulating() then
			return
		end
		-- until prediction takes over (and if it ever stops), both rotors show the same delayed
		-- state and the gap would read as no latency
		if RunService:GetPredictionStatus(predicted) ~= Enum.PredictionStatus.Predicted then
			return
		end

		local gap = normalizeDegrees(predictedHinge.CurrentAngle - delayedHinge.CurrentAngle)
		local latency = gap / SPEED_DEGREES
		if latency >= 0 then
			sum += latency
			count += 1
		end

		local now = time()
		if now >= nextReport then
			nextReport = now + REPORT_INTERVAL
			if count > 0 then
				Remote:FireServer(sum / count)
			end
			sum = 0
			count = 0
		end
	end)
end

return CentralClient
